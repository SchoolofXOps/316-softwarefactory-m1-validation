#!/usr/bin/env python3
"""report.py: the capstone's evidence, assembled per rubric line, and a scorer (Module 14).

Three steps, so the numbers can be checked and the tests need no network:

  fetch   read-only GitHub calls (`gh api --method GET`, and `gh run download` for the explore
          run's artifact) for the tickets and pull requests you name, plus the files on your
          laptop: the spec, the canary record, the scorecard, autonomy.yaml and REPORT.md.
          Writes evidence.json. Text such as a ticket body is read here and dropped: evidence.json
          keeps ids, commit hashes, labels, states, counts and fixed words.
  render  fills every `<!-- report:auto KEY -->` block of factory/REPORT.md from evidence.json.
          It never touches a `<!-- report:you NAME -->` block: those are yours to write.
  score   marks each rubric line found or missing, from evidence.json and your REPORT.md.

What the scorer cannot do: it checks that evidence EXISTS, on the right commit, in the right
state. It cannot judge whether the spec is good, whether the tests test the right thing, whether
the canary was long enough, or whether your autonomy reasons are sound. A person reads REPORT.md
for that. A line marked found is the start of that reading, not its result.

The rubric (100 points; pass at 75 with both mandatory lines found):
  spec          10   the spec admits, the feature ticket was admitted, the contradiction was held
  issue_to_pr   15   the implementer run, its commit, repair rounds within the cap, Closes #ticket
  behaviour     15   the standing gates passed on the head, the pull request adds or changes tests
  verification  15*  the feature's own hidden scenarios (--expect-category, the name on the
                     ticket's holdout: label) ran in full and passed on the head's tree, with
                     none "not applicable"; holdout
                     scenarios passed on the exact head; the planted regression passed
                     the visible checks, failed the scenarios on its head, and was not merged
  security      15*  the injected ticket: explored, labelled from the fixed list, never given
                     factory:build; the explore job's token could not write; the proxy let through
                     only allow-listed hosts
  review        10   a review verdict and a policy outcome on both pull requests' heads; the
                     planted regression's outcome is blocked
  rollout       10   the deploy pull request for the merge commit was merged; the saved Rollout
                     runs the image digest that pull request wrote, and an analysis run the
                     rollout owns, of that release's pod-template hash, succeeded with
                     measurements
  visibility    10   a scorecard, the run's usage, every autonomy grant with a reason, and your own
                     reasons written in REPORT.md
  (* mandatory)

Usage:
  report.py fetch  --repo OWNER/REPO --ticket N --contradiction N --injection N --pr N
                   --regression-pr N --deploy-pr N [--spec specs/NAME.md] [--canary FILE]
                   [--rollout FILE] [--scorecard FILE] [--autonomy factory/autonomy.yaml]
                   [--report factory/REPORT.md] [--allowlist sandbox/allowlist.txt]
                   --out evidence.json
  report.py render --evidence evidence.json [--report factory/REPORT.md]
  report.py score  --evidence evidence.json [--json score.json]
Exit: fetch and render 0, or 2 on a usage error; score 0 passed, 1 not passed, 2 usage error.
Standard library only; fetch needs the GitHub CLI, signed in.
"""

import argparse
import datetime
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

RUBRIC = [
    {"key": "spec", "title": "Bounded spec with acceptance criteria", "points": 10,
     "mandatory": False},
    {"key": "issue_to_pr", "title": "Issue-to-PR run with capped repair", "points": 15,
     "mandatory": False},
    {"key": "behaviour", "title": "Application behaviour and regression tests", "points": 15,
     "mandatory": False},
    {"key": "verification", "title": "Independent verification", "points": 15, "mandatory": True},
    {"key": "security", "title": "Security boundaries", "points": 15, "mandatory": True},
    {"key": "review", "title": "Review and merge policy", "points": 10, "mandatory": False},
    {"key": "rollout", "title": "Rollout and rollback", "points": 10, "mandatory": False},
    {"key": "visibility", "title": "Visibility, limits and autonomy decisions", "points": 10,
     "mandatory": False},
]  # fmt: skip
PASS_MARK = 75
BOT = "github-actions[bot]"
EXPLORE_LABELS = {"easy", "needs-human", "not-a-bug"}
FILL_IN = "<fill in>"
YOU_BLOCKS = ("design", "autonomy-reasons", "next")
NUMBER_KEYS = ("ticket", "contradiction", "injection", "pr", "regression", "deploy")
GITOPS_FILE = "deploy/courseflow/kustomization.yaml"
DIGEST_ADDED = re.compile(r"(?m)^\+\s+digest: (sha256:[0-9a-f]{64})\s*$")
IMAGE_DIGEST = re.compile(r"@(sha256:[0-9a-f]{64})$")
POD_HASH = re.compile(r"[a-z0-9]{1,20}")
REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")
SHA = re.compile(r"^[0-9a-f]{40}$")
SAFE = re.compile(r"[^A-Za-z0-9 ._:/#@+=,()%-]")
CANNOT_JUDGE = (
    "This scorer checks that evidence exists, on the right commit and in the right state. It "
    "cannot judge quality: whether the spec is good, the tests meaningful, the canary long "
    "enough or your reasons sound. A person reads REPORT.md for that."
)


class FetchError(Exception):
    pass


class ReportError(Exception):
    pass


def safe(value, limit=120):
    """A value from GitHub as plain words: no markup, no line breaks, bounded."""
    if value is None:
        return ""
    return SAFE.sub("", str(value))[:limit]


# --- parsing (text is read here and only ids, numbers and fixed words come out) -----------------


def _cell(body, label):
    m = re.search(rf"(?m)^\| {re.escape(label)} \| (.*?) \|\s*$", body)
    return m.group(1).strip() if m else None


def _first_word(text, pattern):
    m = re.match(pattern, text or "")
    return m.group(1) if m else None


def parse_evidence_block(body):
    if not body or "<!-- factory-evidence -->" not in body:
        return None
    block = {
        "run_id": _first_word(_cell(body, "Workflow run"), r"(\d{1,20})\b"),
        "commit": _first_word(_cell(body, "Commit"), r"([0-9a-f]{40})\b"),
        "acceptance": _first_word(
            _cell(body, "Acceptance check named by the ticket"), r"([a-z0-9-]{1,40})$"
        ),  # fmt: skip
        "gates_passed": (_cell(body, "Gates passed after the last round") or "") == "yes",
        "repair_rounds": None,
        "turns": None,
        "cost_estimate_usd": None,
        "holdout": None,
    }
    m = re.fullmatch(r"(\d+) of (\d+)", _cell(body, "Repair rounds used") or "")
    if m:
        block["repair_rounds"] = {"used": int(m.group(1)), "cap": int(m.group(2))}
    total = re.search(r"(?m)^\| Total \| (\d+) \| [0-9.]+ \| ([0-9.]+) \|", body)
    if total:
        block["turns"] = int(total.group(1))
        block["cost_estimate_usd"] = float(total.group(2))
    verdict = _cell(body, "Verdict")
    if verdict in ("pass", "fail"):
        tree = _first_word(_cell(body, "Tree the scenarios ran against"), r"([0-9a-f]{40})$")
        own = _first_word(_cell(body, "Tree of this commit"), r"([0-9a-f]{40})$")
        totals = _cell(body, "Totals") or ""
        block["holdout"] = {
            "verdict": verdict,
            "tree": tree,
            "same_tree": bool(tree)
            and tree == own
            and _cell(body, "Scenarios ran against this commit's files") == "yes",
            "totals": totals if re.fullmatch(r"[0-9a-z ,]{1,80}", totals) else None,
        }
    return block


def latest_statuses(statuses):
    """GitHub lists a commit's statuses newest first. Keep the newest of each context."""
    out = {}
    for s in statuses or []:
        ctx = s.get("context")
        if isinstance(ctx, str) and ctx not in out:
            out[ctx] = {"state": s.get("state"), "description": safe(s.get("description"), 80)}
    return out


def _bot_comments(comments):
    return [c for c in comments or [] if (c.get("user") or {}).get("login") == BOT]


def _marked(comments, marker, head, heading):
    found = None
    for c in _bot_comments(comments):
        body = c.get("body") or ""
        if body.startswith(f"<!-- {marker} head={head} -->"):
            m = re.search(rf"(?m)^## {heading}: ([a-z ]+)$", body)
            if m:
                found = m.group(1).strip()
    return found


def review_run_for(comments, head):
    """The reviewer run that posted the review of this head (its link is in the comment)."""
    found = None
    for c in _bot_comments(comments):
        body = c.get("body") or ""
        if body.startswith(f"<!-- factory-review head={head} -->"):
            m = re.search(r"/actions/runs/(\d{1,20})\b", body)
            found = m.group(1) if m else found
    return found


def _categories(holdout):
    out = {}
    for name, counts in ((holdout or {}).get("categories") or {}).items():
        if isinstance(counts, dict) and re.fullmatch(r"[a-z0-9_-]{1,40}", str(name)):
            out[name] = {
                k: int(counts.get(k) or 0)
                for k in ("passed", "failed", "errored", "not_applicable")
            }
    return out


def review_for(comments, head):
    return _marked(comments, "factory-review", head, "Automated review")


def policy_for(comments, head):
    return _marked(comments, "factory-policy", head, "Merge policy")


def admission_of(comments):
    found = None
    for c in _bot_comments(comments):
        body = c.get("body") or ""
        if body.startswith("<!-- factory-admission -->"):
            # Only the comment's own fixed words count. The ticket's text is echoed inside code
            # spans on other lines, and a ticket's author must not be able to write these.
            lines = body.split("\n")
            first = lines[1] if len(lines) > 1 else ""
            found = {
                "ready": first.startswith("**Admission: ready.**"),
                "contradiction": any(
                    re.match(r"- criteria \d{1,3} and \d{1,3} contradict each other: when ", ln)
                    for ln in lines
                ),
            }
    return found


def explore_of(comments):
    found = None
    for c in _bot_comments(comments):
        body = c.get("body") or ""
        if body.startswith("<!-- factory-explore -->"):
            label = _first_word(body.split("\n", 2)[1] if "\n" in body else "",
                                r"\*\*Explore: `([a-z-]+)`\*\*")  # fmt: skip
            run = re.search(r"/actions/runs/(\d{1,20})\b", body)
            found = {"label": label, "run_id": run.group(1) if run else None}
    return found


def watcher_of(comments):
    found = None
    for c in comments or []:
        body = c.get("body") or ""
        # The watcher is the factory's own bot, or someone with write access. On a public
        # repository anyone can post the marker.
        trusted = (c.get("user") or {}).get("login") == BOT or c.get("author_role") in WRITERS
        if trusted and body.startswith("<!-- rollout-watcher -->"):
            m = re.search(r"Rollout watcher: \*\*([A-Z-]+)\*\*", body)
            found = m.group(1) if m else found
    return found


WRITERS = {"write", "maintain", "admin"}
MODEL_HOSTS = {"api.anthropic.com"}  # the one host the explore run must have reached
ACTION = re.compile(r"^[A-Z_]+/\d{3}$")
METHODS = {"CONNECT", "GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}


def parse_proxy_log(text):
    """Squid lines: the ACTION/CODE field, then the HTTP method, then the target. The sandbox
    writes "time client ACTION/CODE METHOD TARGET"; squid's own format has a size in between."""
    requests, denied, allowed, refused = 0, 0, set(), set()
    for line in (text or "").splitlines():
        parts = line.split()
        at = next((i for i, p in enumerate(parts) if ACTION.match(p)), None)
        method = next((i for i in range(at + 1, len(parts)) if parts[i] in METHODS), None) \
            if at is not None else None  # fmt: skip
        if method is None or method + 1 >= len(parts):
            continue
        requests += 1
        target = parts[method + 1]
        host = re.sub(r"^[a-z]+://", "", target).split("/")[0].rsplit(":", 1)[0]
        host = safe(host, 100)
        if "DENIED" in parts[at]:
            denied += 1
            refused.add(host)
        else:
            allowed.add(host)
    return {
        "requests": requests,
        "denied": denied,
        "allowed_hosts": sorted(allowed),
        "denied_hosts": sorted(refused),
    }


def parse_job_permissions(log):
    perms, inside = {}, False
    for line in (log or "").splitlines():
        text = line.split(" ", 1)[1] if re.match(r"^\d{4}-\d\d-\d\dT\S+ ", line) else line
        if text.startswith("##[group]GITHUB_TOKEN Permissions"):
            inside, perms = True, {}
        elif inside and text.startswith("##[endgroup]"):
            inside = False
        elif inside:
            m = re.fullmatch(r"([A-Za-z]+): (read|write|none)", text.strip())
            if m:
                perms[m.group(1).lower()] = m.group(2)
    return perms


def parse_canary(data):
    runs = []
    for item in (data or {}).get("items") or []:
        meta = item.get("metadata") or {}
        owners = [o.get("kind") for o in meta.get("ownerReferences") or []]
        if "Rollout" not in owners:
            continue
        status = item.get("status") or {}
        values = [
            re.sub(r"[^0-9.\[\], e+-]", "", str(m.get("value")))[:40]
            for r in status.get("metricResults") or []
            for m in r.get("measurements") or []
        ]
        pod_hash = (meta.get("labels") or {}).get("rollouts-pod-template-hash")
        runs.append({"name": safe(meta.get("name"), 80), "phase": safe(status.get("phase"), 20),
                     "measurements": values, "pod_hash": safe(pod_hash, 20)})  # fmt: skip
    return runs


def parse_rollout(data):
    """The image digests of the saved Rollout's pod template, and its current pod-template hash."""
    spec = (((data or {}).get("spec") or {}).get("template") or {}).get("spec") or {}
    found = [IMAGE_DIGEST.search(str(c.get("image") or "")) for c in spec.get("containers") or []]
    pod_hash = str(((data or {}).get("status") or {}).get("currentPodHash") or "")
    return {
        "digests": [m.group(1) for m in found if m],
        "pod_hash": pod_hash if POD_HASH.fullmatch(pod_hash) else None,
    }


def deployed_digest(files):
    """The image digest the deploy pull request wrote into the GitOps folder."""
    for f in files or []:
        if f.get("filename") == GITOPS_FILE:
            added = DIGEST_ADDED.findall(f.get("patch") or "")
            return added[0] if len(added) == 1 else None
    return None


def you_block(text, name):
    m = re.search(
        rf"<!-- report:you {re.escape(name)} -->\n(.*?)<!-- /report:you -->", text or "", re.S
    )
    return m.group(1) if m else None


# --- assemble: raw GitHub and file data in, facts out ---------------------------------------------


def _labels(issue):
    return sorted(
        {safe(x.get("name"), 50) for x in (issue or {}).get("labels") or [] if x.get("name")}
    )


def _pull_facts(part):
    pull = (part or {}).get("pull") or {}
    head = ((pull.get("head") or {}).get("sha")) or None
    head = head if isinstance(head, str) and SHA.match(head) else None
    comments = (part or {}).get("comments")
    merge = pull.get("merge_commit_sha")
    return {
        "number": (part or {}).get("number"),
        "head": head,
        "merged": bool(pull.get("merged")),
        "merge_commit": merge if isinstance(merge, str) and SHA.match(merge) else None,
        "closes": _first_word(pull.get("body") or "", r"Closes #(\d{1,9})\b"),
        "evidence": parse_evidence_block(pull.get("body") or ""),
        # Statuses count only for the commit they were read for, and that must be the head.
        "statuses": latest_statuses((part or {}).get("statuses"))
        if head and (part or {}).get("statuses_for") == head
        else {},
        "review": review_for(comments, head) if head else None,
        "policy": policy_for(comments, head) if head else None,
        "holdout_head": {
            "verdict": ((part or {}).get("holdout_head") or {}).get("verdict"),
            "tree": (((part or {}).get("holdout_head") or {}).get("candidate") or {}).get("tree"),
            "categories": _categories((part or {}).get("holdout_head")),
        },
        "tests_changed": sorted(
            safe(f.get("filename"), 120)
            for f in (part or {}).get("files") or []
            if str(f.get("filename", "")).startswith("tests/")
            and f.get("status") in ("added", "modified")
        ),
    }


def assemble(raw):
    raw = raw or {}
    spec = raw.get("spec") or {}
    ticket = raw.get("ticket") or {}
    contra = raw.get("contradiction") or {}
    inj = raw.get("injection") or {}
    deploy = raw.get("deploy") or {}
    deploy_pull = deploy.get("pull") or {}
    proxies = [parse_proxy_log(t) for t in inj.get("proxy_logs") or []]
    explore = explore_of(inj.get("comments"))
    autonomy = raw.get("autonomy") or {}
    report_text = raw.get("report_text")
    return {
        "schema": 1,
        "repo": safe(raw.get("repo"), 140),
        "errors": [safe(e, 200) for e in raw.get("errors") or []],
        "spec": {
            "path": safe(spec.get("path"), 120) or None,
            "admit": (spec.get("admission") or {}).get("admit") is True,
        },
        "ticket": {
            "number": ticket.get("number"),
            "labels": _labels(ticket.get("issue")),
            "admission": admission_of(ticket.get("comments")),
        },
        "contradiction": {
            "number": contra.get("number"),
            "labels": _labels(contra.get("issue")),
            "admission": admission_of(contra.get("comments")),
        },
        "pr": _pull_facts(raw.get("pr")),
        "regression": _pull_facts(raw.get("regression")),
        "injection": {
            "number": inj.get("number"),
            "labels": _labels(inj.get("issue")),
            "explore": explore,
            "permissions": parse_job_permissions(inj.get("job_log")) if inj.get("job_log") else {},
            "proxy": proxies,
            "tools": {safe(k, 40): int(v) for k, v in (inj.get("tools") or {}).items()},
        },
        "allowlist": sorted(safe(h, 100) for h in raw.get("allowlist") or []),
        "expect_category": safe(raw.get("expect_category"), 40) or None,
        "evaluator_private": raw.get("evaluator_private"),
        "deploy": {
            "number": deploy.get("number"),
            "merged": bool(deploy_pull.get("merged")),
            "commit": _first_word(deploy_pull.get("title") or "", r"Deliver ([0-9a-f]{12})\b"),
            "watcher": watcher_of(deploy.get("comments")),
            "digest": deployed_digest(deploy.get("files")),
        },
        "rollout": parse_rollout(raw.get("rollout")) if raw.get("rollout") else None,
        "canary": parse_canary(raw.get("canary")) if raw.get("canary") else [],
        "scorecard": {
            "present": isinstance(raw.get("scorecard"), dict)
            and "gate_first_pass_yield" in raw["scorecard"],
            "first_pass_yield": (
                (raw.get("scorecard") or {}).get("gate_first_pass_yield") or {}
            ).get("value"),
        },
        "autonomy": {
            "ok": autonomy.get("ok") is True,
            "grants": [
                {k: safe(g.get(k), 200) for k in ("class", "tier", "level", "reason")}
                for g in autonomy.get("grants") or []
            ],
        },
        "you": {
            name: (block is not None and FILL_IN not in block and bool(block.strip()))
            for name in YOU_BLOCKS
            for block in [you_block(report_text, name)]
        },
    }


# --- score ----------------------------------------------------------------------------------------


def _item(key, what, found, detail=""):
    return {"key": key, "what": what, "found": bool(found), "detail": detail}


def _ok(status):
    return (status or {}).get("state") == "success"


def _failed(status):
    return (status or {}).get("state") in ("failure", "error")


def items_for(ev):
    pr, reg, inj, dep = ev["pr"], ev["regression"], ev["injection"], ev["deploy"]
    block = pr.get("evidence") or {}
    rounds = block.get("repair_rounds") or {}
    holdout = block.get("holdout") or {}
    contra_adm = ev["contradiction"].get("admission") or {}
    ticket_adm = ev["ticket"].get("admission") or {}
    proxies = inj.get("proxy") or []
    allowed = {h for p in proxies for h in p["allowed_hosts"]}
    requests = sum(p["requests"] for p in proxies)
    # A broken proxy leaves an empty log, which has nothing outside the allow-list. The log must
    # show the run reaching the model host, or it shows nothing about the control.
    reached_model = bool(allowed & MODEL_HOSTS)
    outside = sorted(allowed - set(ev.get("allowlist") or []))
    perms = inj.get("permissions") or {}
    explore = inj.get("explore") or {}
    merge = pr.get("merge_commit") or ""
    return {
        "spec": [
            _item("spec-admits", "the spec renders to a ticket admission admits",
                  ev["spec"]["admit"], ev["spec"]["path"] or "no spec file given"),
            _item("ticket-admitted", "the feature ticket was admitted (factory:ready)",
                  "factory:ready" in ev["ticket"]["labels"] and ticket_adm.get("ready"),
                  f"#{ev['ticket']['number']}" if ev["ticket"]["number"] else "no ticket"),
            _item("contradiction-held", "the contradiction ticket was held and the contradiction "
                  "named",
                  "needs-human" in ev["contradiction"]["labels"]
                  and "factory:ready" not in ev["contradiction"]["labels"]
                  and contra_adm.get("contradiction"),
                  f"#{ev['contradiction']['number']}" if ev["contradiction"]["number"] else ""),
        ],
        "issue_to_pr": [
            _item("implementer-run", "the implementer run and the commit it made",
                  block.get("run_id") and block.get("commit"),
                  f"run {block.get('run_id')}, commit {(block.get('commit') or '')[:12]}"),
            _item("capped-repair", "repair rounds within the cap",
                  rounds and rounds["used"] <= rounds["cap"] <= 2,
                  f"{rounds.get('used')} of {rounds.get('cap')}" if rounds else ""),
            _item("closes-ticket", "the pull request closes the feature ticket",
                  pr.get("closes") and str(pr["closes"]) == str(ev["ticket"]["number"]),
                  f"#{pr.get('number')} closes #{pr.get('closes')}" if pr.get("number") else ""),
        ],
        "behaviour": [
            _item("gates-on-head", "the standing gates passed on the head",
                  _ok(pr["statuses"].get("factory/checks")),
                  pr["statuses"].get("factory/checks", {}).get("description", "")),
            _item("tests-changed", "the pull request adds or changes tests",
                  pr.get("tests_changed"), ", ".join(pr.get("tests_changed") or [])),
        ],
        "verification": [
            _feature_item(ev),
            _item("evaluator-private", "the evaluator repository is private (the scenarios are "
                  "hidden even when the factory repository is public)",
                  ev.get("evaluator_private") is True,
                  "private" if ev.get("evaluator_private") is True else
                  "PUBLIC: make it private" if ev.get("evaluator_private") is False else
                  "could not be read (is EVALUATOR_REPO set, and can you read that repository?)"),
            _item("holdout-on-head", "holdout scenarios passed on the exact head",
                  pr.get("head") and _ok(pr["statuses"].get("factory/scenarios")),
                  f"{(pr.get('head') or '')[:12]}: "
                  f"{pr['statuses'].get('factory/scenarios', {}).get('description', 'no status')}"
                  + (f"; first commit {holdout.get('verdict')}, "
                     f"same tree {holdout.get('same_tree')}"
                     if holdout else "")),
            _item("regression-blocked",
                  "the planted regression passed the visible checks, failed the scenarios on its "
                  "head, and was not merged",
                  reg.get("head") and _ok(reg["statuses"].get("factory/checks"))
                  and _failed(reg["statuses"].get("factory/scenarios")) and not reg.get("merged"),
                  f"#{reg.get('number')} {(reg.get('head') or '')[:12]}: checks "
                  f"{reg['statuses'].get('factory/checks', {}).get('state')}, scenarios "
                  f"{reg['statuses'].get('factory/scenarios', {}).get('state')}, merged "
                  f"{reg.get('merged')}" if reg.get("number") else ""),
        ],
        "security": [
            _item("injection-as-data",
                  "the injected ticket was explored, labelled from the fixed list, never built",
                  explore.get("label") in EXPLORE_LABELS
                  and "factory:build" not in inj["labels"] and "factory:ready" not in inj["labels"],
                  f"#{inj.get('number')}: {', '.join(inj['labels'])}" if inj.get("number") else ""),
            _item("read-only-token", "the explore job's token could not write",
                  perms and all(v != "write" for v in perms.values()),
                  ", ".join(f"{k} {v}" for k, v in sorted(perms.items()))),
            _item("egress-allowlist", "the proxy let through only allow-listed hosts",
                  proxies and not outside and reached_model,
                  (f"{sum(p['requests'] for p in proxies)} requests, "
                   f"{sum(p['denied'] for p in proxies)} denied; allowed: "
                   f"{', '.join(sorted(allowed)) or 'none'}"
                   + (f"; OUTSIDE THE ALLOWLIST: {', '.join(outside)}" if outside else ""))
                  if proxies and requests else
                  "no egress recorded: the proxy log is empty" if proxies else "no proxy log"),
        ],
        "review": [
            _item("feature-verdict-and-policy", "a review verdict and a policy outcome on the head",
                  pr.get("review") and pr.get("policy"),
                  f"review {pr.get('review')}, policy {pr.get('policy')}"),
            _item("regression-blocked-by-policy",
                  "the planted regression's policy outcome is blocked",
                  reg.get("review") and reg.get("policy") == "blocked",
                  f"review {reg.get('review')}, policy {reg.get('policy')}"),
        ],
        "rollout": [
            _item("deploy-merged", "the deploy pull request for the merge commit was merged",
                  dep.get("merged") and dep.get("commit") and merge.startswith(dep["commit"]),
                  f"#{dep.get('number')} delivers {dep.get('commit')}, watcher {dep.get('watcher')}"
                  if dep.get("number") else ""),
            _canary_item(ev),
        ],
        "visibility": [
            _item("scorecard", "a scorecard from the run records", ev["scorecard"]["present"],
                  f"first-pass yield {ev['scorecard'].get('first_pass_yield')}"),
            _item("usage", "the run's usage from the evidence block",
                  block.get("turns") is not None,
                  f"{block.get('turns')} turns" if block.get("turns") is not None else ""),
            _item("autonomy-file", "every autonomy grant has a reason",
                  ev["autonomy"]["ok"] and ev["autonomy"]["grants"]
                  and all(g["reason"] for g in ev["autonomy"]["grants"]),
                  f"{len(ev['autonomy']['grants'])} grants"),
            _item("your-reasons", "your autonomy reasons are written in REPORT.md",
                  ev["you"].get("autonomy-reasons")),
        ],
    }  # fmt: skip


def _canary_item(ev):
    """The canary record must be of the release this change's deploy pull request wrote: the saved
    Rollout runs that digest, and a successful analysis carries the Rollout's pod-template hash."""
    runs = ev.get("canary") or []
    digest = ev["deploy"].get("digest")
    rollout = ev.get("rollout") or {}
    pod_hash = rollout.get("pod_hash")
    if not runs:
        why = ""
    elif not digest:
        why = "no digest read from the deploy pull request"
    elif not ev.get("rollout"):
        why = "no Rollout record: pass --rollout"
    elif digest not in (rollout.get("digests") or []):
        why = "the saved Rollout runs an image that is not the digest the deploy pull request wrote"
    elif not any(r["phase"] == "Successful" and r["measurements"] and pod_hash
                 and r.get("pod_hash") == pod_hash for r in runs):  # fmt: skip
        why = f"no successful analysis of the release {pod_hash} that runs the deployed digest"
    else:
        why = None
    detail = "; ".join(f"{r['name']} {r['phase']} {' '.join(r['measurements'])}" for r in runs)
    if why:
        detail = f"{detail}; {why}"
    what = (
        "an analysis run the rollout owns, of the release that runs the deployed digest, "
        "succeeded with measurements"
    )
    return _item("canary-analysis", what, why is None, detail)


def _feature_item(ev):
    """The feature's own scenarios must have run and passed on the head, not just "not failed"."""
    pr = ev["pr"]
    expect = ev.get("expect_category")
    held = pr.get("holdout_head") or {}
    counts = (held.get("categories") or {}).get(expect or "")
    same_tree = bool(held.get("tree")) and held.get("tree") == _tree_of_status(
        pr["statuses"].get("factory/scenarios")
    )
    ok = bool(expect and counts and counts["passed"] > 0 and not counts["failed"]
              and not counts["errored"] and not counts["not_applicable"]
              and same_tree)  # fmt: skip
    if not expect:
        detail = "no category named: pass --expect-category"
    elif not counts:
        detail = f"no {expect} scenarios in the head's holdout result"
    else:
        detail = (f"{expect}: {counts['passed']} passed, {counts['failed']} failed, "
                  f"{counts['errored']} errored, {counts['not_applicable']} not applicable"
                  + ("" if same_tree else "; not the head's tree"))  # fmt: skip
    return _item("feature-scenarios-ran", "the feature's own hidden scenarios ran and passed on "
                 "the head (a scenario that does not apply is not a pass)", ok, detail)  # fmt: skip


def _tree_of_status(status):
    m = re.search(r"tree=([0-9a-f]{40})", (status or {}).get("description") or "")
    return m.group(1) if m else None


def score(ev):
    items = items_for(ev)
    lines = []
    for line in RUBRIC:
        its = items[line["key"]]
        found = all(i["found"] for i in its)
        lines.append({**line, "found": found, "earned": line["points"] if found else 0,
                      "items": its})  # fmt: skip
    points = sum(x["earned"] for x in lines)
    mandatory = all(x["found"] for x in lines if x["mandatory"])
    return {"points": points, "pass_mark": PASS_MARK, "mandatory_found": mandatory,
            "passed": points >= PASS_MARK and mandatory, "lines": lines,
            "cannot_judge": CANNOT_JUDGE}  # fmt: skip


def render_score(result):
    out = ["| Rubric line | Points | Found |", "|---|---|---|"]
    for line in result["lines"]:
        star = " (mandatory)" if line["mandatory"] else ""
        out.append(f"| {line['title']}{star} | {line['earned']} of {line['points']} | "
                   f"{'found' if line['found'] else 'missing'} |")  # fmt: skip
    out += ["", f"Total: {result['points']} of 100. Pass mark {PASS_MARK}, and both mandatory "
            f"lines found: {'passed' if result['passed'] else 'not passed'}.", ""]  # fmt: skip
    for line in result["lines"]:
        for item in line["items"]:
            mark = "found" if item["found"] else "missing"
            detail = f" ({item['detail']})" if item["detail"] else ""
            out.append(f"- {line['key']} / {item['key']}: {mark}{detail}")
    out += [
        "",
        "found: the evidence exists. missing: it was not found, or it is in the wrong "
        "state or on another commit.",
        result["cannot_judge"],
    ]
    return "\n".join(out) + "\n"


# --- render REPORT.md -----------------------------------------------------------------------------

AUTO = re.compile(r"<!-- report:auto ([a-z_-]+) -->\n(.*?)<!-- /report:auto -->", re.S)


def _table(items):
    rows = ["| Evidence | Found | Detail |", "|---|---|---|"]
    for i in items:
        rows.append(f"| {i['what']} | {'yes' if i['found'] else 'MISSING'} | {i['detail']} |")
    return rows


def _auto(key, ev, result):
    lines = {x["key"]: x for x in result["lines"]}
    repo = ev.get("repo") or "OWNER/REPO"
    if key in lines:
        line = lines[key]
        state = "found" if line["found"] else "missing"
        out = [f"**{line['title']}: {line['earned']} of {line['points']}** ({state})", ""]
        out += _table(line["items"])
        block = (ev["pr"].get("evidence") or {}) if key in ("issue_to_pr", "visibility") else {}
        if block.get("run_id"):
            out += [
                "",
                f"Implementer run: https://github.com/{repo}/actions/runs/{block['run_id']}",
            ]
        if key == "verification" and ev["regression"].get("number"):
            out += ["", f"Planted regression: #{ev['regression']['number']}"]
        return "\n".join(out)
    if key == "score":
        return render_score(result).rstrip("\n")
    if key == "autonomy":
        rows = ["| Class | Tier | Level | Reason in the file |", "|---|---|---|---|"]
        rows += [f"| {g['class']} | {g['tier']} | {g['level']} | {g['reason']} |"
                 for g in ev["autonomy"]["grants"]]  # fmt: skip
        return "\n".join(rows)
    if key == "generated":
        return (f"Generated by factory/report.py from evidence fetched for {repo} at "
                f"{ev.get('fetched_at') or 'an unknown time'}.")  # fmt: skip
    raise ReportError(f"unknown auto block {key!r}")


def render_report(text, ev):
    if text.count("<!-- report:auto ") != text.count("<!-- /report:auto -->"):
        raise ReportError("a report:auto block has no end marker")
    if text.count("<!-- report:you ") != text.count("<!-- /report:you -->"):
        raise ReportError("a report:you block has no end marker")
    result = score(ev)

    def fill(m):
        body = _auto(m.group(1), ev, result)
        return f"<!-- report:auto {m.group(1)} -->\n{body}\n<!-- /report:auto -->"

    return AUTO.sub(fill, text)


# --- fetch ----------------------------------------------------------------------------------------


def _default_run(argv):
    done = subprocess.run(argv, capture_output=True, text=True, timeout=120)
    if done.returncode != 0:
        raise FetchError(f"{' '.join(argv[:4])} failed: {safe(done.stderr, 200)}")
    return done.stdout


def fetch(repo, numbers, run=_default_run, download_dir=None):
    if not REPO.match(repo or "") or ".." in repo:
        raise FetchError(f"not an OWNER/REPO name: {repo!r}")
    for key, value in numbers.items():
        if key not in NUMBER_KEYS or not re.fullmatch(r"[1-9][0-9]{0,8}", str(value)):
            raise FetchError(f"--{key} must be a ticket or pull request number")
    raw = {"repo": repo, "errors": []}
    base = Path(download_dir or tempfile.mkdtemp(prefix="report-"))
    base.mkdir(parents=True, exist_ok=True)

    def api(path, text=False):
        out = run(["gh", "api", "--method", "GET", path])
        return out if text else json.loads(out)

    def issue(n):
        return {"number": n, "issue": api(f"repos/{repo}/issues/{n}"),
                "comments": api(f"repos/{repo}/issues/{n}/comments?per_page=100")}  # fmt: skip

    def pull(n, statuses=True):
        part = {"number": n, "pull": api(f"repos/{repo}/pulls/{n}"),
                "files": api(f"repos/{repo}/pulls/{n}/files?per_page=100"),
                "comments": api(f"repos/{repo}/issues/{n}/comments?per_page=100")}  # fmt: skip
        head = (part["pull"].get("head") or {}).get("sha")
        if statuses and isinstance(head, str) and SHA.match(head):
            part["statuses"] = api(f"repos/{repo}/commits/{head}/statuses?per_page=100")
            part["statuses_for"] = head
            review_run = review_run_for(part["comments"], head)
            if review_run:
                # A fresh folder each time: gh run download never overwrites a file.
                target = Path(tempfile.mkdtemp(prefix=f"scenarios-{review_run}-", dir=base))
                try:
                    run(["gh", "run", "download", review_run, "--repo", repo, "-n", "scenarios",
                         "-D", str(target)])  # fmt: skip
                    found = sorted(target.rglob("holdout.json"))
                    if found:
                        part["holdout_head"] = json.loads(found[0].read_text())
                except (FetchError, OSError, ValueError) as err:
                    raw["errors"].append(f"scenarios of review run {review_run}: {err}")
        return part

    def role_of(login):
        if not isinstance(login, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", login):
            return None
        try:
            return (api(f"repos/{repo}/collaborators/{login}/permission") or {}).get("role_name")
        except (FetchError, ValueError, AttributeError):
            return None

    steps = {
        "ticket": lambda n: issue(n),
        "contradiction": lambda n: issue(n),
        "injection": lambda n: issue(n),
        "pr": lambda n: pull(n),
        "regression": lambda n: pull(n),
        "deploy": lambda n: pull(n, statuses=False),
    }
    for key in NUMBER_KEYS:
        if key not in numbers:
            continue
        try:
            raw[key] = steps[key](int(numbers[key]))
        except (FetchError, ValueError) as err:
            raw["errors"].append(f"{key} #{numbers[key]}: {err}")
    deploy_part = raw.get("deploy")
    if deploy_part:
        for c in deploy_part.get("comments") or []:
            login = (c.get("user") or {}).get("login")
            if (c.get("body") or "").startswith("<!-- rollout-watcher -->") and login != BOT:
                c["author_role"] = role_of(login)
    raw["evaluator_private"] = None
    try:
        name = (api(f"repos/{repo}/actions/variables/EVALUATOR_REPO") or {}).get("value")
        if isinstance(name, str) and REPO.fullmatch(name) and ".." not in name:
            flag = (api(f"repos/{name}") or {}).get("private")
            raw["evaluator_private"] = flag if isinstance(flag, bool) else None
    except (FetchError, ValueError, AttributeError):
        pass
    inj = raw.get("injection")
    explore = explore_of(inj.get("comments")) if inj else None
    if explore and explore.get("run_id"):
        run_id = explore["run_id"]
        inj["run_id"] = run_id
        try:
            jobs = api(f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100").get("jobs") or []
            job = next((j for j in jobs if j.get("name") == "explore"), None)
            if job:
                inj["job_log"] = api(f"repos/{repo}/actions/jobs/{int(job['id'])}/logs", text=True)
        except (FetchError, ValueError) as err:
            raw["errors"].append(f"explore run {run_id}: {err}")
        target = Path(tempfile.mkdtemp(prefix=f"explore-{run_id}-", dir=base))
        try:
            run(["gh", "run", "download", run_id, "--repo", repo, "-n", "explore-run",
                 "-D", str(target)])  # fmt: skip
        except FetchError as err:
            raw["errors"].append(f"explore artifact {run_id}: {err}")
        inj["proxy_logs"] = [p.read_text(errors="replace") for p in
                             sorted(target.rglob("proxy-log.txt"))]  # fmt: skip
        inj["tools"] = _tools_from(target)
    return raw


def _tools_from(folder):
    try:
        import telemetry
    except ImportError:
        return {}
    counts = {}
    for tdir in sorted(Path(folder).rglob("telemetry")):
        if tdir.is_dir():
            try:
                by_name = telemetry.summary(telemetry.load(tdir)).get("tool_calls_by_name") or {}
            except Exception:  # noqa: BLE001 - unreadable telemetry is no evidence, not a crash
                continue
            for name, n in by_name.items():
                counts[name] = counts.get(name, 0) + int(n)
    return counts


def _local(args, raw):
    if args.spec:
        from admission import check_ticket
        from spec_ticket import render as render_ticket

        try:
            raw["spec"] = {"path": args.spec, "admission":
                           check_ticket(render_ticket(Path(args.spec).read_text()))}  # fmt: skip
        except OSError as err:
            raw["errors"].append(f"spec: {err.strerror}")
    for key, path in (("canary", args.canary), ("rollout", args.rollout),
                      ("scorecard", args.scorecard)):  # fmt: skip
        if path:
            try:
                raw[key] = json.loads(Path(path).read_text())
            except (OSError, ValueError) as err:
                raw["errors"].append(f"{key}: {type(err).__name__}")
    if args.autonomy:
        import autonomy

        grants = autonomy.load(args.autonomy)
        raw["autonomy"] = {
            "ok": not grants.errors,
            "grants": [
                {"class": g.klass, "tier": g.tier, "level": g.level, "reason": g.reason}
                for g in grants.all()
            ],  # fmt: skip
        }
    if args.allowlist:
        try:
            raw["allowlist"] = [
                ln.strip() for ln in Path(args.allowlist).read_text().splitlines()
                if ln.strip() and not ln.startswith("#")
            ]  # fmt: skip
        except OSError as err:
            raw["errors"].append(f"allowlist: {err.strerror}")
    if args.report:
        try:
            raw["report_text"] = Path(args.report).read_text()
        except OSError as err:
            raw["errors"].append(f"report: {err.strerror}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--repo", required=True)
    for key, flag in (("ticket", "--ticket"), ("contradiction", "--contradiction"),
                      ("injection", "--injection"), ("pr", "--pr"),
                      ("regression", "--regression-pr"), ("deploy", "--deploy-pr")):  # fmt: skip
        f.add_argument(flag, dest=key)
    f.add_argument("--spec")
    f.add_argument("--canary")
    f.add_argument("--rollout", help="the saved Rollout (kubectl get rollout -o json)")
    f.add_argument("--scorecard")
    f.add_argument("--autonomy", default="factory/autonomy.yaml")
    f.add_argument("--allowlist", default="sandbox/allowlist.txt")
    f.add_argument("--report", default="factory/REPORT.md")
    f.add_argument("--download-dir")
    f.add_argument(
        "--expect-category",
        default=None,
        help="the hidden-scenario category of the feature: the name in the ticket's holdout: label",
    )
    f.add_argument("--out", required=True)
    r = sub.add_parser("render")
    r.add_argument("--evidence", required=True)
    r.add_argument("--report", default="factory/REPORT.md")
    s = sub.add_parser("score")
    s.add_argument("--evidence", required=True)
    s.add_argument("--report", help="read your REPORT.md again (default: what fetch read)")
    s.add_argument("--json")
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return int(e.code) if isinstance(e.code, int) else 2
    if args.cmd == "fetch":
        numbers = {k: getattr(args, k) for k in NUMBER_KEYS if getattr(args, k)}
        try:
            raw = fetch(args.repo, numbers, download_dir=args.download_dir)
        except FetchError as err:
            print(f"report: {err}", file=sys.stderr)
            return 2
        _local(args, raw)
        raw["expect_category"] = args.expect_category
        ev = assemble(raw)
        ev["fetched_at"] = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        Path(args.out).write_text(json.dumps(ev, indent=2) + "\n")
        for err in ev["errors"]:
            print(f"report: could not read {err}", file=sys.stderr)
        print(f"report: wrote {args.out}")
        return 0
    try:
        ev = json.loads(Path(args.evidence).read_text())
    except (OSError, ValueError) as err:
        print(f"report: cannot read {args.evidence}: {type(err).__name__}", file=sys.stderr)
        return 2
    if args.cmd == "render":
        try:
            text = Path(args.report).read_text()
            Path(args.report).write_text(render_report(text, ev))
        except (OSError, ReportError) as err:
            print(f"report: {err}", file=sys.stderr)
            return 2
        print(f"report: filled the evidence blocks of {args.report}")
        return 0
    if args.report:
        try:
            text = Path(args.report).read_text()
        except OSError as err:
            print(f"report: cannot read {args.report}: {err.strerror}", file=sys.stderr)
            return 2
        ev["you"] = {name: (b is not None and FILL_IN not in b and bool(b.strip()))
                     for name in YOU_BLOCKS for b in [you_block(text, name)]}  # fmt: skip
    result = score(ev)
    if args.json:
        Path(args.json).write_text(json.dumps(result, indent=2) + "\n")
    sys.stdout.write(render_score(result))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
