#!/usr/bin/env python3
"""rework_guard.py: what a rework round may do, and when a person takes over.

next      After a verdict: rework, needs_human, or none. The round counts come from commits on the
          pull request branch that carry a `Factory-Rework-Round: N` trailer on a line of their own;
          a comment or a label cannot reset it. The cap is two rounds. A person takes over when:
          the verdict is unusable, no blocker or major finding survived, the cap is reached, the
          pull request touches files an unattended run may not touch (.github/, factory/, an
          existing test, ...), or a finding points at such a file.
check     After the rework agent ran, in its checkout: every changed file must be named in a kept
          blocker or major finding, or be a NEW file under tests/. Nothing deleted. At least one
          file changed.

What the pull request changed comes from static.json, where review_input.py put git's own list. A
missing or unreadable list goes to a person. (`--diff` reads the text of a diff instead, by hand.)
With --tree, `check` compares that tree with HEAD instead of reading the checkout's status.

Usage:
  rework_guard.py next  --verdict FILE (--static FILE | --diff FILE) --commits-json FILE
                        [--out FILE]
  rework_guard.py check --repo DIR --verdict FILE [--tree TREE]
Exit: next 0 (action is in the output), check 0 ok / 1 violations, 2 usage error.
Standard library only.
"""

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import changed_paths  # noqa: E402
import diffparse  # noqa: E402
import safe_text  # noqa: E402

CAP = 2
TRAILER = re.compile(r"^Factory-Rework-Round: (\d+)\s*$", re.M)
BLOCKING = ("blocker", "major")


def rounds_used(messages):
    seen = set()
    for message in messages:
        seen.update(int(n) for n in TRAILER.findall(message or ""))
    return len(seen)


def named_files(verdict):
    names = {
        f["file"]
        for f in verdict.get("findings") or []
        if isinstance(f, dict) and f.get("severity") in BLOCKING and isinstance(f.get("file"), str)
    }
    return sorted(names)


def files_from_static(static):
    changes = static.get("changes")
    if not isinstance(changes, list) or not changes:
        return [{"path": "", "old_path": "", "status": "?"}]  # never allowed: a person decides
    return [{**c, "old_path": c["path"]} for c in changes]


def next_step(verdict, used, pr_files):
    verdict = verdict if isinstance(verdict, dict) else {}
    word = verdict.get("verdict")
    if word == "pass":
        return {"action": "none", "reason": "the review passed", "round": used}
    if word != "fail":
        return {"action": "needs_human", "reason": "the review could not be used", "round": used}
    named = named_files(verdict)
    if not named:
        return {
            "action": "needs_human",
            "round": used,
            "reason": "no blocker or major finding survived the checks, so there is nothing to fix",
        }
    if used >= CAP:
        return {
            "action": "needs_human",
            "round": used,
            "named": named,
            "reason": f"the cap of {CAP} rework rounds is used up and the review still fails; "
            "two is a rule, not a guess: a third round is a person's decision",
        }
    existing = set()
    violations = []
    for f in pr_files:
        for path, status in ((f["path"], f["status"]),) + (
            ((f["old_path"], "D"),) if f["status"] == "R" else ()
        ):
            reason = changed_paths.classify(status, path, existing)
            if reason:
                violations.append(path)
        if "new_mode" in f and changed_paths.mode_reason(f["old_mode"], f["new_mode"], f["status"]):
            violations.append(f["path"])
    if violations:
        return {
            "action": "needs_human",
            "round": used,
            "named": named,
            "reason": "the pull request touches files an unattended run may not change: "
            + ", ".join(safe_text.printable(p) or "(unknown)" for p in sorted(set(violations))),
        }
    return {
        "action": "rework",
        "round": used + 1,
        "named": named,
        "reason": f"round {used + 1} of {CAP}",
    }


def check_delta(entries, named):
    """entries: [(status, path)] of what the rework agent changed in its checkout."""
    violations = []
    if not entries:
        return {
            "ok": False,
            "violations": [
                {"path": "", "reason": "no file changed, so nothing in the review was fixed"}
            ],
        }
    for status, path in entries:
        if status == "D":
            violations.append({"path": path, "reason": "a deletion is not a fix"})
        elif path in named and status in ("M", "A"):
            continue
        elif (
            status == "A" and path.startswith("tests/") and not path.startswith("tests/known_bugs/")
        ):
            continue
        else:
            violations.append({"path": path, "reason": "not named by a finding and not a new test"})
    return {"ok": not violations, "violations": violations}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("next")
    n.add_argument("--verdict", required=True)
    given = n.add_mutually_exclusive_group(required=True)
    given.add_argument("--static")
    given.add_argument("--diff")
    n.add_argument("--commits-json", required=True)
    n.add_argument("--out")
    c = sub.add_parser("check")
    c.add_argument("--repo", default=".")
    c.add_argument("--verdict", required=True)
    c.add_argument("--tree")
    args = parser.parse_args(argv)
    try:
        verdict = json.loads(Path(args.verdict).read_text())
        if args.cmd == "next":
            if args.static:
                files = files_from_static(json.loads(Path(args.static).read_text()))
            else:
                files = diffparse.parse(Path(args.diff).read_text(errors="replace"))
            commits = json.loads(Path(args.commits_json).read_text())
            result = next_step(verdict, rounds_used(commits), files)
            if args.out:
                Path(args.out).write_text(json.dumps(result, indent=2) + "\n")
            print(json.dumps(result))
            return 0
        if args.tree:
            changes = changed_paths.tree_changes(args.repo, "HEAD", args.tree)
            entries = [(c["status"], c["path"]) for c in changes]
        else:
            raw = changed_paths.run_git(
                args.repo, "status", "--porcelain=v1", "-z", "--untracked-files=all"
            )
            entries = [(e[0], e[1]) for e in changed_paths.parse_porcelain_z(raw)]
    except (OSError, ValueError, RuntimeError) as error:
        print(f"rework_guard: {error}", file=sys.stderr)
        return 2
    result = check_delta(entries, named_files(verdict))
    print(json.dumps(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
