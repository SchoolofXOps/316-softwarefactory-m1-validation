#!/usr/bin/env python3
"""scorecard.py: measure the factory on outcomes, from the GitHub API and the run records.

Two steps, so the numbers can be checked and the tests need no network:

  fetch   read-only `gh api` calls (GET only). Reads the pull requests, their reviews and commits,
          the factory's status comments on tickets, and the default branch's history. Text such as
          a pull request body is read here and dropped: the snapshot keeps numbers, dates, ids and
          fixed words.
  report  computes the scorecard from a snapshot and prints a table (and JSON with --json).

The measures, and what each one does NOT tell you, are in the deep dive. In short:

  gate first-pass yield  of the runs that reached the workflow's gates, the share that passed in
                         round 0. Escalations (gates still failing after the last round) count in
                         the denominator; a holdout failure does not (the gates had passed).
  review wait            hours from a pull request opening to the first decision by a person: a
                         review that is not a bot's, a merge or a close. By group: factory pull
                         requests, deploy pull requests (`deliver/...`), people's.
  rework rounds          commits with a `Factory-Rework-Round:` trailer, in every pull request (the
                         rework workflow also answers reviews of people's pull requests).
  lead time              ticket opened to merge (factory pull requests), and to release when a
                         deploy pull request names the merge commit.
  reverts after 7 / 30   merged pull requests reverted within 7 or 30 days, out of those merged at
                         least that long ago (younger ones cannot be judged yet). Also shown:
                         reverted so far, at any age, which is a floor, not a rate.
  usage per merged PR    turns and the client's cost estimate from the evidence blocks of ALL
                         factory pull requests, merged or not, divided by the merged ones; tokens
                         from the run records (Module 11) when you pass them.

Usage:
  scorecard.py fetch  --repo OWNER/REPO --out snapshot.json [--records DIR]
  scorecard.py report --snapshot snapshot.json [--now ISO] [--json card.json]
Standard library only; `fetch` needs the GitHub CLI, signed in.
"""

import argparse
import datetime
import json
import re
import statistics
import subprocess
import sys
from pathlib import Path

SMALL = 5
MARKER = "<!-- factory-implementer -->"
TRAILER = re.compile(r"(?m)^Factory-Rework-Round:\s*\d+\s*$")
DELIVER = re.compile(r"^Deliver ([0-9a-f]{7,40})\b")


# --- parsing (text is read here and only numbers come out) ---------------------------------------


def _cells(body, label):
    match = re.search(rf"(?m)^\| {re.escape(label)} \| (.*)$", body)
    return [c.strip() for c in match.group(1).split("|")] if match else None


def _int(text):
    return int(text) if text and re.fullmatch(r"\d+", text) else None


def _float(text):
    return float(text) if text and re.fullmatch(r"\d+(\.\d+)?", text) else None


def parse_evidence(body):
    if not body or "<!-- factory-evidence -->" not in body:
        return None
    rounds = _cells(body, "Repair rounds used")
    passed = _cells(body, "Gates passed after the last round")
    total = _cells(body, "Total") or []
    used = re.match(r"(\d+) of \d+", rounds[0]) if rounds else None
    gate = passed[0] if passed else None
    return {
        "repair_rounds_used": int(used.group(1)) if used else None,
        "gates_passed": {"yes": True, "no": False}.get(gate),
        "turns": _int(total[0]) if len(total) > 0 else None,
        "agent_seconds": _float(total[1]) if len(total) > 1 else None,
        "cost_reported_usd": _float(total[2]) if len(total) > 2 else None,
    }


def parse_status_comment(body):
    if not body or not body.startswith(MARKER):
        return None
    text = body[len(MARKER) :].lstrip()
    escalated = re.match(r"\*\*Stopped after (\d+) repair rounds?", text)
    if escalated:
        return {"kind": "escalated", "rounds": int(escalated.group(1))}
    if text.startswith("**Stopped: the holdout scenarios did not pass"):
        return {"kind": "holdout_failed", "rounds": None}
    return None


def reverts_of(commits):
    found = {}
    for commit in commits:
        message = commit.get("message") or ""
        for sha in re.findall(r"This reverts commit ([0-9a-f]{7,40})", message):
            found[sha] = commit["date"]
        title = re.match(r'Revert "(.+)"', message.splitlines()[0] if message else "")
        if title and not re.search(r"This reverts commit", message):
            found[f"title:{title.group(1)}"] = commit["date"]
    return found


# --- fetch (GET only) ----------------------------------------------------------------------------


def gh(path):
    done = subprocess.run(
        ["gh", "api", "--paginate", "--slurp", path], capture_output=True, text=True, timeout=300
    )
    if done.returncode != 0:
        raise RuntimeError(f"gh api {path.split('?')[0]} failed")
    pages = json.loads(done.stdout)
    out = []
    for page in pages:
        out.extend(page if isinstance(page, list) else [page])
    return out


def is_bot(user):
    return bool(user) and (
        user.get("type") == "Bot" or str(user.get("login", "")).endswith("[bot]")
    )


def fetch(repo, records_dir=None):
    pulls, issues, escalations = [], {}, []
    for item in gh(f"repos/{repo}/pulls?state=all&per_page=100"):
        head = item["head"]["ref"]
        # A factory pull request is one the factory opened (a bot) from a branch of this
        # repository. The branch name alone proves nothing: anyone can open a pull request from a
        # fork with that name and an evidence table of their own.
        source = (item["head"].get("repo") or {}).get("full_name")
        trusted = source == repo and is_bot(item.get("user"))
        issue = re.fullmatch(r"factory/issue-(\d+)", head) if trusted else None
        reviews = [
            {"at": r["submitted_at"], "bot": is_bot(r.get("user"))}
            for r in gh(f"repos/{repo}/pulls/{item['number']}/reviews?per_page=100")
            if r.get("submitted_at")
        ]
        # Rework (Module 8) runs on any reviewed pull request, not only the factory's.
        commits = gh(f"repos/{repo}/pulls/{item['number']}/commits?per_page=100")
        rework = sum(1 for c in commits if TRAILER.search(c["commit"]["message"]))
        pulls.append(
            {
                "number": item["number"],
                "title": item["title"],
                "head": head,
                "untrusted": bool(head.startswith("factory/issue-") and not trusted),
                "bot": is_bot(item.get("user")),
                "created_at": item["created_at"],
                "merged_at": item.get("merged_at"),
                "closed_at": item.get("closed_at"),
                "merge_commit_sha": item.get("merge_commit_sha") if item.get("merged_at") else None,
                "issue": int(issue.group(1)) if issue else None,
                "evidence": parse_evidence(item.get("body")) if issue else None,
                "reviews": reviews,
                "rework_rounds": rework,
            }
        )
    for item in gh(f"repos/{repo}/issues?state=all&per_page=100"):
        if "pull_request" in item:
            continue
        issues[str(item["number"])] = item["created_at"]
        if not item.get("comments"):
            continue
        for comment in gh(f"repos/{repo}/issues/{item['number']}/comments?per_page=100"):
            if not is_bot(comment.get("user")):
                continue
            status = parse_status_comment(comment.get("body"))
            if status:
                escalations.append({"issue": item["number"], "at": comment["created_at"], **status})
    branch = gh(f"repos/{repo}")[0]["default_branch"]
    history = [
        {
            "sha": c["sha"],
            "date": c["commit"]["committer"]["date"],
            "message": c["commit"]["message"],
        }
        for c in gh(f"repos/{repo}/commits?sha={branch}&per_page=100")
    ]
    snapshot = {
        "repository": repo,
        "fetched_at": now_iso(),
        "pulls": pulls,
        "issues": issues,
        "escalations": escalations,
        "reverts": reverts_of(history),
    }
    if records_dir:
        snapshot["records"] = [
            json.loads(p.read_text()) for p in sorted(Path(records_dir).rglob("run-record.json"))
        ]
    return snapshot


# --- compute -------------------------------------------------------------------------------------


def now_iso():
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def ts(text):
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00")) if text else None


def hours(start, end):
    return (ts(end) - ts(start)).total_seconds() / 3600


def spread(values):
    values = [v for v in values if v is not None]
    if not values:
        return {"n": 0, "median": None, "max": None}
    return {"n": len(values), "median": statistics.median(values), "max": max(values)}


def ratio(part, whole):
    return part / whole if whole else None


def group_of(pull):
    if pull["head"].startswith("factory/issue-") and not pull.get("untrusted"):
        return "factory"
    if pull["head"].startswith("deliver/"):
        return "deploy"
    return "people"


def compute(snap, now=None):
    now = now or now_iso()
    pulls = snap.get("pulls", [])
    factory = [p for p in pulls if group_of(p) == "factory"]
    merged = [p for p in pulls if p.get("merged_at")]
    escalated = [e for e in snap.get("escalations", []) if e["kind"] == "escalated"]

    # gate first-pass yield
    with_gates = [
        p for p in factory if p.get("evidence") and p["evidence"]["gates_passed"] is not None
    ]
    first = [
        p
        for p in with_gates
        if p["evidence"]["gates_passed"] and p["evidence"]["repair_rounds_used"] == 0
    ]
    runs = len(with_gates) + len(escalated)
    yield_ = {
        "passed_first_time": len(first),
        "runs_with_a_gate_result": runs,
        "value": ratio(len(first), runs),
    }

    # review wait
    waits = {}
    for name in ("factory", "deploy", "people"):
        values, waiting = [], 0
        for p in (x for x in pulls if group_of(x) == name):
            human = sorted(r["at"] for r in p.get("reviews", []) if not r["bot"])
            decisions = [t for t in (human[:1] + [p.get("merged_at"), p.get("closed_at")]) if t]
            if decisions:
                values.append(hours(p["created_at"], min(decisions, key=ts)))
            else:
                waiting += 1
        waits[name] = {**spread(values), "still_waiting": waiting}

    # rework
    by_group = {
        name: sum(p.get("rework_rounds", 0) for p in pulls if group_of(p) == name)
        for name in ("factory", "deploy", "people")
    }
    rework = {
        "total": sum(by_group.values()),
        "prs": len(pulls),
        "by_group": by_group,
        "prs_with_rework": sum(1 for p in pulls if p.get("rework_rounds")),
    }

    # lead time
    issues = snap.get("issues", {})
    deliveries = [(m.group(1), p["merged_at"]) for p in merged if (m := DELIVER.match(p["title"]))]
    to_merge, to_release = [], []
    for p in factory:
        opened = issues.get(str(p.get("issue")))
        if not (opened and p.get("merged_at")):
            continue
        to_merge.append(hours(opened, p["merged_at"]))
        sha = p.get("merge_commit_sha") or ""
        released = [at for prefix, at in deliveries if sha.startswith(prefix)]
        if released:
            to_release.append(hours(opened, min(released, key=ts)))
    lead = {"ticket_to_merge": spread(to_merge), "ticket_to_release": spread(to_release)}

    # reverts
    reverts = snap.get("reverts", {})

    def reverted_at(p):
        sha = p.get("merge_commit_sha") or ""
        return [
            at
            for key, at in reverts.items()
            if (len(key) >= 7 and sha.startswith(key))
            or key in (f"title:{p['title']}", f"title:{p['title']} (#{p['number']})")
        ]

    revert_view = {
        "so_far": {"reverted": sum(1 for p in merged if reverted_at(p)), "merged": len(merged)}
    }
    for days in (7, 30):
        old = [p for p in merged if hours(p["merged_at"], now) >= days * 24]
        hit = 0
        for p in old:
            when = reverted_at(p)
            if any(0 <= hours(p["merged_at"], at) <= days * 24 for at in when):
                hit += 1
        revert_view[f"within_{days}_days"] = {
            "reverted": hit,
            "merged_long_enough_ago": len(old),
            "value": ratio(hit, len(old)),
        }

    # usage per merged pull request
    merged_factory = [p for p in factory if p.get("merged_at")]
    evidences = [p["evidence"] for p in factory if p.get("evidence")]

    def per_merged(values):
        values = [v for v in values if v is not None]
        return sum(values) / len(merged_factory) if values and merged_factory else None

    records = snap.get("records") or []
    usage = {
        "merged_factory_prs": len(merged_factory),
        "turns": per_merged([e["turns"] for e in evidences]),
        "cost_reported_usd": per_merged([e["cost_reported_usd"] for e in evidences]),
        "runs_without_a_usage_record": len(snap.get("escalations", [])),
        "tokens_from_run_records": per_merged(
            [((r.get("totals") or {}).get("tokens") or {}).get("total") for r in records]
        ),
        "run_records": len(records),
    }
    return {
        "repository": snap.get("repository"),
        "computed_at": now,
        "gate_first_pass_yield": yield_,
        "review_wait_hours": waits,
        "rework_rounds": rework,
        "lead_time_hours": lead,
        "reverts": revert_view,
        "usage_per_merged_pr": usage,
    }


# --- render --------------------------------------------------------------------------------------


def _pct(value):
    return "no data" if value is None else f"{value:.0%}"


def _h(value):
    return "no data" if value is None else f"{value:.1f} h"


def _n(n):
    return f"{n}" + (" (small sample)" if 0 < n < SMALL else "")


def render(card):
    y = card["gate_first_pass_yield"]
    rows = [
        (
            "Gate first-pass yield",
            _pct(y["value"]),
            f"{y['passed_first_time']} of {_n(y['runs_with_a_gate_result'])} runs "
            "passed in round 0",
        ),
    ]
    for name, w in card["review_wait_hours"].items():
        rows.append(
            (
                f"Review wait, {name} pull requests (median)",
                _h(w["median"]),
                f"{_n(w['n'])} decided, {w['still_waiting']} still waiting, longest {_h(w['max'])}",
            )
        )
    r = card["rework_rounds"]
    rows.append(
        (
            "Rework rounds",
            str(r["total"]),
            f"over {_n(r['prs'])} pull requests, {r['prs_with_rework']} with any "
            f"(factory {r['by_group']['factory']}, people {r['by_group']['people']})",
        )
    )
    for key, label in (
        ("ticket_to_merge", "Lead time, ticket to merge (median)"),
        ("ticket_to_release", "Lead time, ticket to release (median)"),
    ):
        lt = card["lead_time_hours"][key]
        rows.append((label, _h(lt["median"]), f"{_n(lt['n'])} changes"))
    so_far = card["reverts"]["so_far"]
    rows.append(
        (
            "Reverted so far, at any age",
            str(so_far["reverted"]),
            f"of {_n(so_far['merged'])} merged pull requests (a floor, not a rate)",
        )
    )
    for days in (7, 30):
        rv = card["reverts"][f"within_{days}_days"]
        rows.append(
            (
                f"Reverted within {days} days",
                _pct(rv["value"]),
                f"{rv['reverted']} of {_n(rv['merged_long_enough_ago'])} merged at least "
                f"{days} days ago",
            )
        )
    u = card["usage_per_merged_pr"]
    turns = "no data" if u["turns"] is None else f"{u['turns']:.1f} turns"
    cost = (
        ""
        if u["cost_reported_usd"] is None
        else f", client estimate {u['cost_reported_usd']:.2f} USD"
    )
    tokens = (
        ""
        if u["tokens_from_run_records"] is None
        else f", {u['tokens_from_run_records']:.0f} tokens from {u['run_records']} run records"
    )
    rows.append(
        (
            "Usage per merged factory pull request",
            turns + cost + tokens,
            f"{_n(u['merged_factory_prs'])} merged; {u['runs_without_a_usage_record']} "
            "escalated runs left no usage on GitHub",
        )
    )
    lines = [
        f"Factory scorecard for {card['repository']}, computed {card['computed_at']}",
        "",
        "| Measure | Value | Based on |",
        "|---|---|---|",
    ]
    lines += [f"| {a} | {b} | {c} |" for a, b, c in rows]
    lines += [
        "",
        "A small sample is fewer than 5. The cost is the client's own estimate, not a bill.",
    ]
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--repo", required=True)
    f.add_argument("--out", required=True)
    f.add_argument("--records")
    r = sub.add_parser("report")
    r.add_argument("--snapshot", required=True)
    r.add_argument("--now")
    r.add_argument("--json")
    args = parser.parse_args(argv)
    if args.cmd == "fetch":
        try:
            snap = fetch(args.repo, args.records)
        except (RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as error:
            print(f"scorecard: {error}", file=sys.stderr)
            return 2
        Path(args.out).write_text(json.dumps(snap, indent=2) + "\n")
        print(f"scorecard: {len(snap['pulls'])} pull requests, {len(snap['issues'])} tickets")
        return 0
    card = compute(json.loads(Path(args.snapshot).read_text()), now=args.now)
    print(render(card), end="")
    if args.json:
        Path(args.json).write_text(json.dumps(card, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
