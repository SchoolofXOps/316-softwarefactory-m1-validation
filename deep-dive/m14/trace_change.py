#!/usr/bin/env python3
"""trace_change.py: follow one change through every record the factory left, by commit and digest.

Every gate in the factory writes its own record: the implementer's evidence block, the holdout
binding, the commit statuses, the review and policy comments, the deploy pull request, the
Rollout and its AnalysisRun. Each record is about SOME bytes. This script checks that they are all
about the SAME bytes, link by link: a run id, a commit, a git tree, an image digest. A link that
does not hold is the finding, whatever each record says on its own.

  collect  read-only `gh api --method GET` calls for the pull request merged as COMMIT, and two
           files you saved from the cluster (`kubectl get rollout courseflow -o json` and
           `kubectl get analysisrun -o json`), into one bundle file
  show     the links and whether each holds (exit 0 all hold, 1 a link is broken)

Usage:
  trace_change.py collect --repo OWNER/REPO --sha MERGE_COMMIT --rollout FILE --analysis FILE
                          --out bundle.json
  trace_change.py show --bundle bundle.json
Standard library only.
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

BOT = "github-actions[bot]"
SHA = re.compile(r"^[0-9a-f]{40}$")
REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def _cell(body, label):
    m = re.search(rf"(?m)^\| {re.escape(label)} \| (.*?) \|\s*$", body or "")
    return m.group(1).strip() if m else ""


def _status(statuses, context):
    for s in statuses or []:  # newest first
        if s.get("context") == context:
            return s
    return {}


def _tree_of(status):
    m = re.search(r"tree=([0-9a-f]{40})", status.get("description") or "")
    return m.group(1) if m else None


def _bot_says(comments, marker, head):
    return any(
        (c.get("user") or {}).get("login") == BOT
        and (c.get("body") or "").startswith(f"<!-- {marker} head={head} -->")
        for c in comments or []
    )


def _link(key, what, ok, detail):
    return {"key": key, "what": what, "ok": bool(ok), "detail": detail}


def bind(d):
    pull = d.get("pull") or {}
    head = (pull.get("head") or {}).get("sha") or ""
    merge = pull.get("merge_commit_sha") or ""
    body = pull.get("body") or ""
    tree = d.get("head_tree") or ""
    first = re.match(r"[0-9a-f]{40}", _cell(body, "Commit"))
    run = re.match(r"\d+", _cell(body, "Workflow run"))
    held_tree = _cell(body, "Tree the scenarios ran against")
    own_tree = _cell(body, "Tree of this commit")
    scen, checks = (
        _status(d.get("statuses"), "factory/scenarios"),
        _status(d.get("statuses"), "factory/checks"),
    )
    deploy = d.get("deploy") or {}
    deployed = DIGEST.search(
        "\n".join(ln for ln in (deploy.get("patch") or "").splitlines() if ln.startswith("+"))
    )
    deployed = deployed.group(0) if deployed else None
    containers = (((d.get("rollout") or {}).get("spec") or {}).get("template") or {}).get(
        "spec", {}
    ).get("containers") or [{}]
    running = DIGEST.search(containers[0].get("image") or "")
    running = running.group(0) if running else None
    pod_hash = ((d.get("rollout") or {}).get("status") or {}).get("currentPodHash")
    runs = [
        a
        for a in (d.get("analysis") or {}).get("items") or []
        if "Rollout"
        in [o.get("kind") for o in (a.get("metadata") or {}).get("ownerReferences") or []]
        and ((a.get("metadata") or {}).get("labels") or {}).get("rollouts-pod-template-hash")
        == pod_hash
    ]
    good = [a for a in runs if (a.get("status") or {}).get("phase") == "Successful"]
    values = [
        m.get("value")
        for a in good
        for r in (a.get("status") or {}).get("metricResults") or []
        for m in r.get("measurements") or []
    ]
    return [
        _link("pr-merged-as-this-commit", "the pull request was merged as this commit",
              SHA.match(merge) and merge == d.get("sha"),
              f"#{pull.get('number')} merge {merge[:12]}" if pull else "no pull request"),
        _link("factory-made-it", "an implementer run made its first commit",
              run and first and (pull.get("user") or {}).get("login") == BOT,
              f"run {run.group(0) if run else '?'} commit {first.group(0)[:12] if first else '?'}"),
        _link("holdout-on-the-first-commit", "the evaluate job's holdout ran on that commit's tree",
              held_tree and held_tree == own_tree
              and _cell(body, "Scenarios ran against this commit's files") == "yes"
              and _cell(body, "Verdict") == "pass",
              f"tree {held_tree[:12] or '?'}"),
        _link("scenarios-on-the-head-tree", "the reviewer's scenarios passed on the head's tree",
              scen.get("state") == "success" and tree and _tree_of(scen) == tree,
              f"head {head[:12]} tree {tree[:12]} status {scen.get('state')} "
              f"tree={(_tree_of(scen) or '?')[:12]}"),
        _link("checks-on-the-head-tree", "the standing gates passed on the head's tree",
              checks.get("state") == "success" and tree and _tree_of(checks) == tree,
              f"status {checks.get('state')} tree={(_tree_of(checks) or '?')[:12]}"),
        _link("review-on-the-head", "the factory's review names the head",
              head and _bot_says(d.get("comments"), "factory-review", head), head[:12]),
        _link("policy-on-the-head", "the factory's policy outcome names the head",
              head and _bot_says(d.get("comments"), "factory-policy", head), head[:12]),
        _link("deploy-names-the-merge", "the deploy pull request delivers the merge commit",
              merge and (deploy.get("title") or "").startswith(f"Deliver {merge[:12]} ")
              and deploy.get("merged_at") and deployed,
              f"#{deploy.get('number')} {deployed[:19] + '...' if deployed else 'no digest'}"),
        _link("cluster-runs-the-deployed-digest", "the Rollout runs the digest the deploy wrote",
              deployed and running == deployed,
              f"{running[:19] + '...' if running else 'no rollout image'}"),
        _link("analysis-of-that-release", "a successful analysis of that release's pods",
              good and values, f"hash {pod_hash}: {' '.join(str(v) for v in values) or 'none'}"),
    ]  # fmt: skip


def render(links):
    rows = ["| Link | Holds | What it compares | Values |", "|---|---|---|---|"]
    for x in links:
        rows.append(
            f"| {x['key']} | {'ok' if x['ok'] else 'BROKEN'} | {x['what']} | {x['detail']} |"
        )
    return "\n".join(rows) + "\n"


def _gh(path):
    done = subprocess.run(["gh", "api", "--method", "GET", path], capture_output=True, text=True,
                          timeout=120)  # fmt: skip
    if done.returncode != 0:
        raise SystemExit(f"trace_change: gh api {path} failed")
    return json.loads(done.stdout)


def collect(repo, sha, rollout, analysis, gh=_gh):
    if not REPO.match(repo) or ".." in repo or not SHA.match(sha):
        raise SystemExit("trace_change: --repo OWNER/REPO and a full 40-character --sha")
    d = {"sha": sha}
    pulls = [p for p in gh(f"repos/{repo}/commits/{sha}/pulls") if p.get("merge_commit_sha") == sha]
    if pulls:
        n = int(pulls[0]["number"])
        d["pull"] = gh(f"repos/{repo}/pulls/{n}")
        head = d["pull"]["head"]["sha"]
        d["head_tree"] = gh(f"repos/{repo}/git/commits/{head}")["tree"]["sha"]
        d["statuses"] = gh(f"repos/{repo}/commits/{head}/statuses?per_page=100")
        d["comments"] = gh(f"repos/{repo}/issues/{n}/comments?per_page=100")
    for p in gh(f"repos/{repo}/pulls?state=closed&per_page=100"):
        if (p.get("title") or "").startswith(f"Deliver {sha[:12]} ") and p.get("merged_at"):
            files = gh(f"repos/{repo}/pulls/{int(p['number'])}/files")
            d["deploy"] = {"number": p["number"], "title": p["title"], "merged_at": p["merged_at"],
                           "patch": "\n".join(f.get("patch") or "" for f in files)}  # fmt: skip
            break
    d["rollout"] = json.loads(Path(rollout).read_text())
    d["analysis"] = json.loads(Path(analysis).read_text())
    return d


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect")
    for flag in ("--repo", "--sha", "--rollout", "--analysis", "--out"):
        c.add_argument(flag, required=True)
    s = sub.add_parser("show")
    s.add_argument("--bundle", required=True)
    args = parser.parse_args(argv)
    if args.cmd == "collect":
        bundle = collect(args.repo, args.sha, args.rollout, args.analysis)
        Path(args.out).write_text(json.dumps(bundle, indent=2) + "\n")
        print(f"trace_change: wrote {args.out}")
        return 0
    links = bind(json.loads(Path(args.bundle).read_text()))
    sys.stdout.write(render(links))
    return 0 if all(x["ok"] for x in links) else 1


if __name__ == "__main__":
    sys.exit(main())
