#!/usr/bin/env python3
"""rollout_watcher.py: read a rollout, decide go or no-go by fixed thresholds, comment on the PR.

It runs on your laptop, because a hosted runner cannot reach a cluster on your laptop. It reads,
with its own read-only kubeconfig (cluster/watcher-kubeconfig.sh):

  the Rollout: phase, whether it was aborted, which step, which image;
  the newest AnalysisRun of the release: its phase and every measured success rate;
  Prometheus, through the API server: requests and server errors of the release's pods;
  the logs of the release's pods: request lines and how many were server errors.

Then `decide` applies the thresholds below, in code, and says GO, NO-GO or HOLD with the numbers
that decided it. With --post it adds one comment to a pull request with `gh pr comment`.

What it cannot do: promote, abort, roll back, scale, merge or edit anything. Before it reads, it
asks the API server what its identity may do (`kubectl auth can-i --list`) and stops if the
answer includes any write. Its only command outside kubectl is `gh pr comment`. A person reads
the comment and decides; the rollout controller has already acted on its own analysis.

Text from the cluster (a controller's message, an image string) ends up in a comment under your
login, so it is cleaned first: one line, no @mention, no markdown that makes a heading, link, code
span, table cell or tag, and a length cap. GO needs `--digest`: without the image digest of the
change you ask about, "whatever is live" could be reported on any pull request. `--post` needs it.

Usage:  python factory/rollout_watcher.py [--kubeconfig FILE] --digest sha256:...
            [--wait SECONDS] [--repo OWNER/REPO --pr N --post] [--out FILE]
Exit:   0 GO, 1 NO-GO, 3 HOLD, 2 refused or could not read. Standard library only.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

MIN_SUCCESS_RATE = 0.95  # the same threshold as the AnalysisTemplate
MIN_REQUESTS = 50  # fewer requests than this in the window decide nothing
MAX_LOG_ERROR_SHARE = 0.05
MIN_LOG_LINES = 20
WINDOW = "10m"
CONTEXT = "factory-m10-watcher"
PROMETHEUS = "/api/v1/namespaces/monitoring/services/prometheus:web/proxy/api/v1/query"
# Verbs that change something. If the identity holds any of them, the watcher refuses to run.
WRITE_VERBS = set("create update patch delete deletecollection escalate bind impersonate *".split())
SELF_REVIEWS = ("selfsubjectreviews.", "selfsubjectaccessreviews.", "selfsubjectrulesreviews.")
MAX_TEXT = 200  # the longest piece of text from the cluster that goes into a comment
NAMESPACES = ("courseflow", "monitoring", "argocd", "argo-rollouts", "default")


class NotReadOnly(Exception):
    pass


@dataclass
class Report:
    phase: str = "unknown"
    aborted: bool = False
    message: str = ""
    current_hash: str = ""
    stable_hash: str = ""
    step: int | None = None
    steps: int = 0
    image: str = ""
    analysis_name: str = ""
    analysis_phase: str = "none"
    analysis_values: list = field(default_factory=list)
    canary_requests: float | None = None
    canary_errors: float | None = None
    log_requests: int = 0
    log_errors: int = 0
    read_at: str = ""


@dataclass
class Decision:
    verdict: str
    reasons: list


def clean(text, limit=MAX_TEXT):
    """Make text from the cluster safe to put in a comment: one line, nothing markdown acts on."""
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(text))  # newlines, tabs, escape codes
    text = re.sub(r"[`|<>\[\]#]", "", text)  # code spans, tables, tags, links, headings, #123
    text = text.replace("@", "(at)")  # a mention
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"^[>*+=~-]+\s*", "", text)  # a quote, list item or rule at the start
    if len(text) > limit:
        text = text[: limit - 3].rstrip() + "..."
    return text


PLAIN_IMAGE = re.compile(r"[a-z0-9][a-z0-9._/-]*@sha256:[0-9a-f]{64}")
PLAIN_WORD = re.compile(r"[A-Za-z0-9._-]{1,64}")


def _plain(value, pattern):
    """The value as it is when it has the expected shape, otherwise cleaned."""
    return value if pattern.fullmatch(str(value)) else clean(value)


def default_runner(argv):
    done = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    if done.returncode != 0:
        raise RuntimeError(f"{' '.join(argv[5:7])} failed: {done.stderr.strip()[:300]}")
    return done.stdout


def _write_rules(can_i_text):
    found = []
    for line in can_i_text.splitlines()[1:]:
        groups = re.findall(r"\[([^\]]*)\]", line)
        if not groups:
            continue
        verbs = set(groups[-1].split())
        resource = line.split()[0] if not line[:1].isspace() else "(non-resource)"
        if verbs & WRITE_VERBS and not resource.startswith(SELF_REVIEWS):
            found.append(f"{resource} {sorted(verbs & WRITE_VERBS)}")
    return found


def observe(run, kubeconfig, context=CONTEXT, namespace="courseflow", rollout="courseflow"):
    base = ["kubectl", "--kubeconfig", kubeconfig, "--context", context]

    writes = []
    for ns in NAMESPACES:
        writes += _write_rules(run(base + ["auth", "can-i", "--list", "-n", ns]))
    if writes:
        raise NotReadOnly(
            "refusing: this identity can write (" + "; ".join(sorted(set(writes))) + "). "
            "The watcher runs only with a read-only identity."
        )

    report = Report(read_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC"))
    ro = json.loads(run(base + ["get", "rollout", rollout, "-n", namespace, "-o", "json"]))
    status = ro.get("status", {})
    report.phase = status.get("phase", "unknown")
    report.aborted = bool(status.get("abort"))
    report.message = status.get("message", "")
    report.current_hash = status.get("currentPodHash", "")
    report.stable_hash = status.get("stableRS", "")
    report.step = status.get("currentStepIndex")
    report.steps = len(ro.get("spec", {}).get("strategy", {}).get("canary", {}).get("steps", []))
    containers = ro.get("spec", {}).get("template", {}).get("spec", {}).get("containers", [])
    report.image = containers[0].get("image", "") if containers else ""

    runs = json.loads(run(base + ["get", "analysisruns", "-n", namespace, "-o", "json"]))
    mine = [
        r
        for r in runs.get("items", [])
        if r["metadata"].get("labels", {}).get("rollouts-pod-template-hash") == report.current_hash
    ]
    mine.sort(key=lambda r: r["metadata"].get("creationTimestamp", ""))
    if mine:
        newest = mine[-1]
        report.analysis_name = newest["metadata"]["name"]
        report.analysis_phase = newest.get("status", {}).get("phase", "Pending")
        for metric in newest.get("status", {}).get("metricResults", []):
            for measurement in metric.get("measurements", []):
                value = re.findall(r"[0-9.]+(?:e[-+]?[0-9]+)?|NaN", str(measurement.get("value")))
                if value and value[0] != "NaN":
                    report.analysis_values.append(round(float(value[0]), 4))

    selector = f'rollouts_pod_template_hash="{report.current_hash}"'
    total = f"sum(increase(courseflow_http_requests_total{{{selector}}}[{WINDOW}]))"
    errors = f'sum(increase(courseflow_http_requests_total{{{selector},status=~"5.."}}[{WINDOW}]))'
    report.canary_requests = _prometheus(run, base, total)
    if report.canary_requests is not None:
        report.canary_errors = _prometheus(run, base, errors) or 0.0

    try:
        text = run(
            base
            + [
                "logs",
                "-n",
                namespace,
                "-l",
                f"rollouts-pod-template-hash={report.current_hash}",
                f"--since={WINDOW}",
                "--tail=-1",
                "--max-log-requests=10",
            ]
        )
    except RuntimeError:
        text = ""  # the pods of an aborted release may be gone; that is not a signal either way
    for line in text.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and record.get("event") == "request":
            if record.get("path") in ("/healthz", "/metrics"):
                continue
            report.log_requests += 1
            report.log_errors += int(record.get("status", 0)) >= 500
    return report


def _prometheus(run, base, query):
    try:
        answer = json.loads(
            run(base + ["get", "--raw", f"{PROMETHEUS}?query={quote(query, safe='')}"])
        )
    except (RuntimeError, ValueError):
        return None
    result = answer.get("data", {}).get("result", [])
    if answer.get("status") != "success" or not result:
        return None
    value = float(result[0]["value"][1])
    return None if value != value else value  # NaN is no data


def decide(report, expected_digest=None):
    no_go, hold = [], []
    if report.aborted or report.phase == "Degraded":
        message = clean(report.message) or "no message"
        no_go.append(f"the rollout was aborted ({clean(report.phase, 40)}): {message}")
    if report.analysis_phase in ("Failed", "Error"):
        values = ", ".join(f"{v:.3f}" for v in report.analysis_values) or "none"
        no_go.append(
            f"analysis {_plain(report.analysis_name, PLAIN_WORD)} is "
            f"{_plain(report.analysis_phase, PLAIN_WORD)}; measured: {values}"
        )
    if report.canary_requests is None:
        hold.append("Prometheus has no request data for this release yet")
    elif report.canary_requests < MIN_REQUESTS:
        hold.append(
            f"too few requests to judge ({report.canary_requests:.0f} < {MIN_REQUESTS} in {WINDOW})"
        )
    else:
        rate = 1 - (report.canary_errors or 0.0) / report.canary_requests
        if rate < MIN_SUCCESS_RATE:
            no_go.append(
                f"success rate {rate:.3f} is below {MIN_SUCCESS_RATE} over "
                f"{report.canary_requests:.0f} requests"
            )
    if report.log_requests >= MIN_LOG_LINES:
        share = report.log_errors / report.log_requests
        if share > MAX_LOG_ERROR_SHARE:
            no_go.append(
                f"logs: {report.log_errors} of {report.log_requests} request lines are server "
                f"errors ({share:.3f} > {MAX_LOG_ERROR_SHARE})"
            )
    if not expected_digest:
        hold.append(
            "no --digest was given, so this cannot say the live release is the image of this "
            "change (a GO needs --digest sha256:...)"
        )
    elif not report.image.endswith("@" + expected_digest):
        image = _plain(report.image, PLAIN_IMAGE) or "nothing"
        hold.append(f"the rollout runs {image}, not the image of this change")
    if report.phase != "Healthy" or report.current_hash != report.stable_hash:
        hold.append(
            f"the rollout is {clean(report.phase, 40)} at step {report.step} of {report.steps}, "
            "not fully promoted"
        )
    if report.analysis_phase != "Successful":
        hold.append(
            f"the analysis has not succeeded (phase {_plain(report.analysis_phase, PLAIN_WORD)})"
        )
    if no_go:
        return Decision("NO-GO", no_go)
    if hold:
        return Decision("HOLD", hold)
    return Decision("GO", ["every check below passed"])


def _n(value):
    if value is None:
        return "no data"
    return f"{value:.0f}" if float(value).is_integer() else f"{value:.1f}"


def render(report, decision):
    rate = (
        f"{1 - (report.canary_errors or 0.0) / report.canary_requests:.3f}"
        if report.canary_requests
        else "no data"
    )
    values = ", ".join(f"{v:.3f}" for v in report.analysis_values) or "none"
    lines = [
        "<!-- rollout-watcher -->",
        f"### Rollout watcher: **{decision.verdict}**",
        "",
        *[f"- {reason}" for reason in decision.reasons],
        "",
        "| What was read | Value |",
        "|---|---|",
        f"| Rollout phase | {clean(report.phase, 40)}{' (aborted)' if report.aborted else ''} |",
        f"| Step | {report.step} of {report.steps} |",
        f"| Release (pod-template hash) | `{_plain(report.current_hash, PLAIN_WORD)}` "
        f"(stable: `{_plain(report.stable_hash, PLAIN_WORD)}`) |",
        f"| Image | `{_plain(report.image, PLAIN_IMAGE)}` |",
        f"| Analysis | {_plain(report.analysis_name, PLAIN_WORD) or 'none'}: "
        f"{_plain(report.analysis_phase, PLAIN_WORD)} |",
        f"| Analysis success rates measured | {values} |",
        f"| Requests to this release, last {WINDOW} (Prometheus) | {_n(report.canary_requests)} |",
        f"| Server errors (5xx), same window | {_n(report.canary_errors)} |",
        f"| Success rate, same window | {rate} |",
        f"| Request lines in the logs / of them 5xx | "
        f"{report.log_requests} / {report.log_errors} |",
        "",
        f"Thresholds (in code): success rate at least {MIN_SUCCESS_RATE}, at least "
        f"{MIN_REQUESTS} requests, at most {MAX_LOG_ERROR_SHARE:.0%} server errors in the logs. "
        f"Read at {report.read_at} with a read-only identity.",
        "",
        "The watcher only reads and comments. It cannot promote, abort or merge: a person decides.",
    ]
    return "\n".join(lines) + "\n"


def post_comment(body, repo, pr, run=None):
    if not re.fullmatch(r"[1-9][0-9]{0,6}", str(pr)):
        raise ValueError("the pull request must be a number")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", str(repo)):
        raise ValueError("the repository must be OWNER/REPO")
    argv = ["gh", "pr", "comment", str(pr), "--repo", repo, "--body-file", "-"]
    if run is None:
        subprocess.run(argv, input=body, text=True, check=True, capture_output=True)
    else:
        run(argv, body)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    scratch = Path(os.environ.get("M10_SCRATCH", Path.home() / "factory" / "m10-scratch"))
    parser.add_argument("--kubeconfig", default=str(scratch / "watcher.kubeconfig"))
    parser.add_argument("--context", default=CONTEXT)
    parser.add_argument("--namespace", default="courseflow")
    parser.add_argument("--rollout", default="courseflow")
    parser.add_argument(
        "--digest", help="the image digest of the change you are asking about (needed for GO)"
    )
    parser.add_argument("--wait", type=int, default=0, help="poll until GO or NO-GO, at most N s")
    parser.add_argument("--repo")
    parser.add_argument("--pr")
    parser.add_argument("--post", action="store_true")
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    if args.digest and not re.fullmatch(r"sha256:[0-9a-f]{64}", args.digest):
        print("rollout_watcher: --digest must be sha256:<64 hex>", file=sys.stderr)
        return 2
    if args.post and not (args.repo and args.pr):
        print("rollout_watcher: --post needs --repo and --pr", file=sys.stderr)
        return 2
    if args.post and not args.digest:
        print(
            "rollout_watcher: --post needs --digest, the image digest of the change the comment "
            "is about",
            file=sys.stderr,
        )
        return 2
    deadline = time.monotonic() + max(0, args.wait)
    try:
        while True:
            report = observe(
                default_runner, args.kubeconfig, args.context, args.namespace, args.rollout
            )
            decision = decide(report, expected_digest=args.digest)
            if decision.verdict != "HOLD" or time.monotonic() >= deadline:
                break
            print(
                f"rollout_watcher: HOLD ({decision.reasons[0]}); reading again in 20s", flush=True
            )
            time.sleep(20)
    except (NotReadOnly, RuntimeError, ValueError) as error:
        print(f"rollout_watcher: {error}", file=sys.stderr)
        return 2
    body = render(report, decision)
    print(body)
    if args.out:
        Path(args.out).write_text(body)
    if args.post:
        post_comment(body, args.repo, args.pr)
        print(f"rollout_watcher: posted on pull request {args.pr}")
    return {"GO": 0, "NO-GO": 1}.get(decision.verdict, 3)


if __name__ == "__main__":
    sys.exit(main())
