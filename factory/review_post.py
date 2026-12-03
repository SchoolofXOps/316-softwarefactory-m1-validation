#!/usr/bin/env python3
"""review_post.py: write the verdict, the policy outcome and the commit statuses on a pull request.

Everything a model wrote is rendered as data: backticks and pipes escaped, `@` broken so nothing is
mentioned, `<` turned into an entity so no HTML comment or tag survives, newlines folded. The
statuses are bound to a commit by GitHub itself: a status is posted on one sha and belongs to it.

Usage:
  review_post.py review --repo R --pr N --verdict FILE --run-url URL --tier TIER
  review_post.py policy --repo R --pr N --head SHA --result FILE --run-url URL
  review_post.py note --repo R --pr N --head SHA --kind K --reason TEXT --run-url URL
  review_post.py status --repo R --sha SHA --context C --state S --description D [--url U]
Environment: GH_TOKEN for gh. Exit 0 done, 1 gh failed, 2 usage error.
Standard library only.
"""

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import merge_policy  # noqa: E402

BOT_NOTE = "The reviewer is a model. Its findings are advice to a person, not a decision."


def one_line(text, limit=400):
    text = re.sub(r"\s+", " ", str(text)).strip()
    text = text.replace("<", "&lt;").replace(">", "&gt;").replace("|", "\\|")
    text = text.replace("@", "@​").replace("`", "'")
    return text[:limit]


def code_span(text, limit=200):
    text = re.sub(r"\s+", " ", str(text)).strip()[:limit]
    text = text.replace("|", "\\|").replace("<", "&lt;").replace("`", "'")
    return f"`{text}`"


def status_for(verdict):
    if verdict == "pass":
        return "success", "pass"
    if verdict == "fail":
        return "failure", "fail"
    return "failure", "unusable"


def render_comment(result, run_url, tier):
    head = result.get("head_sha") or "unknown"
    counts = result.get("counts") or {}
    reasons = counts.get("dropped_by_reason") or {}
    dropped = ", ".join(f"{k} {v}" for k, v in sorted(reasons.items())) or "none"
    lines = [
        f"<!-- factory-review head={head} -->",
        f"## Automated review: {result.get('verdict', 'unusable')}",
        "",
        f"Commit `{head[:12]}`. Risk tier from the paths: **{tier}**. Run: {run_url}",
        "",
        f"Findings kept {counts.get('kept', 0)} of {counts.get('proposed', 0)} proposed. "
        f"Dropped by the checks: {dropped}. A finding is kept only if it quotes a line that is in "
        "the diff, in the file it names, under a rule from REVIEW.md.",
        "",
    ]
    if result.get("reason"):
        lines += [f"Why: {one_line(result['reason'])}", ""]
    if result.get("summary"):
        lines += [f"Reviewer's summary: {one_line(result['summary'], 600)}", ""]
    findings = result.get("findings") or []
    if findings:
        lines += [
            "| File and line | Rule | Severity | Quoted line | Finding |",
            "|---|---|---|---|---|",
        ]
        for f in findings:
            lines.append(
                f"| {one_line(f['file'], 120)}:{int(f['line'])} | {one_line(f['rule'], 10)} | "
                f"{one_line(f['severity'], 10)} | {code_span(f['quote'])} | {one_line(f['message'])} |"  # noqa: E501
            )
        lines.append("")
    lines += [BOT_NOTE]
    return "\n".join(lines) + "\n"


def render_stale(for_sha, head_sha, run_url):
    return (
        f"<!-- factory-review-stale head={head_sha} -->\n"
        f"A review run for commit `{for_sha[:7]}` finished after the branch moved to "
        f"`{head_sha[:7]}`. It was not posted as a verdict for the new commit. Run: {run_url}\n"
    )


def render_policy(result, head, run_url):
    outcome = result.get("outcome")
    names = {
        "ready_for_human_merge": "ready for human merge",
        "needs_code_owner": "needs a code owner",
        "needs_human": "needs a person",
        "blocked": "blocked",
        "merge_without_human_review": "merge without human review",
    }
    lines = [
        f"<!-- factory-policy head={head} -->",
        f"## Merge policy: {names.get(outcome, 'blocked')}",
        "",
        f"Commit `{head[:12]}`, tier **{result.get('tier')}**. Run: {run_url}",
        "",
    ]
    for reason in result.get("reasons") or []:
        lines.append(f"- {one_line(reason)}")
    for note in result.get("notes") or []:
        lines.append(f"- note: {one_line(note)}")
    lines += [
        "",
        "The policy never merges. Merging is a person's act unless a later module switches "
        "the fourth outcome on.",
    ]
    return "\n".join(lines) + "\n"


NOTES = {
    "needs_human": (
        "A person takes over this pull request. The factory stops here.",
        "needs-human",
    ),
    "rework_started": ("A rework round was started. It may change only what the review named.", ""),
    "rework_failed": (
        "The rework round did not produce a change that could be pushed. A person takes over.",
        "needs-human",
    ),
    "rework_pushed": ("A rework round pushed a new commit. The review runs again on it.", ""),
}


def render_note(kind, head, run_url, reason):
    text, _ = NOTES[kind]
    return (
        f"<!-- factory-handoff head={head} -->\n## Factory: {kind.replace('_', ' ')}\n\n"
        f"{text}\n\nWhy: {one_line(reason)}\n\nCommit `{head[:12]}`. Run: {run_url}\n"
        + ("\nThe pull request now carries `needs-human`.\n" if NOTES[kind][1] else "")
    )


def gh(*args):
    return subprocess.run(["gh", *args], capture_output=True, text=True)


def set_status(repo, sha, context, state, description, url=None):
    cmd = [
        "api",
        "-X",
        "POST",
        f"repos/{repo}/statuses/{sha}",
        "-f",
        f"state={state}",
        "-f",
        f"context={context}",
        "-f",
        f"description={description[:140]}",
    ]
    if url:
        cmd += ["-f", f"target_url={url}"]
    return gh(*cmd)


def comment(repo, pr, text):
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as handle:
        handle.write(text)
    return gh("pr", "comment", str(pr), "--repo", repo, "--body-file", handle.name)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("review")
    r.add_argument("--repo", required=True)
    r.add_argument("--pr", required=True)
    r.add_argument("--verdict", required=True)
    r.add_argument("--run-url", required=True)
    r.add_argument("--tier", required=True)
    p = sub.add_parser("policy")
    p.add_argument("--repo", required=True)
    p.add_argument("--pr", required=True)
    p.add_argument("--head", required=True)
    p.add_argument("--result", required=True)
    p.add_argument("--run-url", required=True)
    n = sub.add_parser("note")
    n.add_argument("--repo", required=True)
    n.add_argument("--pr", required=True)
    n.add_argument("--head", required=True)
    n.add_argument("--kind", required=True, choices=sorted(NOTES))
    n.add_argument("--reason", required=True)
    n.add_argument("--run-url", required=True)
    s = sub.add_parser("status")
    s.add_argument("--repo", required=True)
    s.add_argument("--sha", required=True)
    s.add_argument("--context", required=True)
    s.add_argument("--state", required=True, choices=["success", "failure", "pending", "error"])
    s.add_argument("--description", required=True)
    s.add_argument("--url")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "status":
            done = set_status(
                args.repo, args.sha, args.context, args.state, args.description, args.url
            )
        elif args.cmd == "note":
            done = comment(
                args.repo, args.pr, render_note(args.kind, args.head, args.run_url, args.reason)
            )
            label = NOTES[args.kind][1]
            if done.returncode == 0 and label:
                done = gh("pr", "edit", str(args.pr), "--repo", args.repo, "--add-label", label)
        elif args.cmd == "review":
            result = json.loads(Path(args.verdict).read_text())
            done = comment(args.repo, args.pr, render_comment(result, args.run_url, args.tier))
            if done.returncode == 0:
                state, word = status_for(result.get("verdict"))
                done = set_status(
                    args.repo, result["head_sha"], "factory/review", state, word, args.run_url
                )
        else:
            result = json.loads(Path(args.result).read_text())
            done = comment(args.repo, args.pr, render_policy(result, args.head, args.run_url))
            if done.returncode == 0:
                state, word = merge_policy.status_for(result.get("outcome"))
                done = set_status(
                    args.repo, args.head, "factory/merge-policy", state, word, args.run_url
                )
    except (OSError, ValueError, KeyError) as error:
        print(f"review_post: {error}", file=sys.stderr)
        return 2
    if done.returncode != 0:
        print(done.stderr.strip(), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
