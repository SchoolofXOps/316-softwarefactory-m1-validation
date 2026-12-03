#!/usr/bin/env python3
"""holdout_expect.py: which hidden-scenario categories must have run for this change?

A scenario that needs a route the candidate does not declare is skipped ("not applicable"), and
the candidate decides what it declares. So the gate cannot decide by itself that the feature's own
scenarios ran. A person says it: a writer puts the label `holdout:<category>` on the ticket (or the
pull request) before the build. This script reads those labels, checks who applied each one with
the same bar as `factory:build` (authorise.py), and prints the categories for
`bind.py decide --expect`.

Usage:  holdout_expect.py --repo OWNER/REPO [--issue N]... [--pr N]... [--github-output FILE]
  --issue N   a ticket or a pull request number: its labels and who applied them
  --pr N      a pull request: itself, and the ticket its description closes ("Closes #N")
Reads with GET only. A read that fails means no expectation (the gate then falls back to the
`incomplete` rule), never a crash and never a guess. Exit 0, or 2 on a usage error.
Standard library only; `gh` must be signed in (GH_TOKEN).
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import authorise  # noqa: E402

REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/(?!\.{1,2}$)[A-Za-z0-9_.-]{1,100}")
NUMBER = re.compile(r"[0-9]{1,9}")
LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:\[bot\])?")
CLOSING = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#(\d{1,9})\b", re.I)


def gh(args):
    done = subprocess.run(["gh", *args], capture_output=True, text=True)
    if done.returncode != 0:
        raise RuntimeError("gh failed")
    return done.stdout


def _read(run, args):
    try:
        return json.loads(run(args))
    except (RuntimeError, ValueError, OSError):
        return None


def _issue(run, repo, number):
    now = _read(run, ["api", "--method", "GET", f"repos/{repo}/issues/{number}"])
    events = _read(
        run, ["api", "--method", "GET", f"repos/{repo}/issues/{number}/events", "--paginate"]
    )
    if not isinstance(now, dict) or not isinstance(events, list):
        return {"labels": [], "events": []}
    labels = [x.get("name") for x in now.get("labels") or [] if isinstance(x, dict)]
    labelled = []
    for event in events:
        if not isinstance(event, dict) or event.get("event") != "labeled":
            continue
        label = (event.get("label") or {}).get("name")
        actor = (event.get("actor") or {}).get("login")
        if isinstance(label, str) and isinstance(actor, str):
            labelled.append({"label": label, "actor": actor})
    return {"labels": labels, "events": labelled}


def expected(repo, issues, prs, run=gh):
    """The expected categories for these numbers (see the module docstring)."""
    numbers = [str(n) for n in issues]
    for pr in prs:
        numbers.append(str(pr))
        body = _read(run, ["pr", "view", str(pr), "--repo", repo, "--json", "body"])
        match = CLOSING.search((body or {}).get("body") or "") if isinstance(body, dict) else None
        if match:
            numbers.append(match.group(1))
    items = [_issue(run, repo, n) for n in dict.fromkeys(numbers)]
    roles = {}
    for item in items:
        for event in item["events"]:
            login = event["actor"]
            if login in roles or not LOGIN.fullmatch(login):
                continue
            data = _read(
                run, ["api", "--method", "GET", f"repos/{repo}/collaborators/{login}/permission"]
            )
            roles[login] = data.get("role_name") if isinstance(data, dict) else None
    return authorise.expected_categories(items, roles)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--issue", action="append", default=[])
    parser.add_argument("--pr", action="append", default=[])
    parser.add_argument("--github-output")
    args = parser.parse_args(argv)
    if not REPO.fullmatch(args.repo) or not all(
        NUMBER.fullmatch(n) for n in [*args.issue, *args.pr]
    ):
        print("holdout_expect: --repo is OWNER/REPO, and the numbers are digits", file=sys.stderr)
        return 2
    categories = expected(args.repo, args.issue, args.pr, run=gh)
    line = f"expect={','.join(categories)}"
    print(line)
    if args.github_output:
        with open(args.github_output, "a") as handle:
            handle.write(line + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
