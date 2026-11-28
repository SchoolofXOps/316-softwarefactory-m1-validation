#!/usr/bin/env python3
"""patch_report.py: what did this patch do to the code, and what did it do to the tests?

Reads a unified diff (the change.patch that factory/run-agent.sh and the workflow write) and says,
from the diff alone: which files, whether an existing test was edited or deleted, how many
assertion lines went away, whether a skip or xfail marker came in.

This is a reading aid, not a verdict. A test can be weakened without removing a line (a `==`
turned into `<=`), and an assertion can be removed because the test was rewritten better. The
output points at what a person reads first.

Usage:  uv run python factory/patch_report.py change.patch      prints JSON
Standard library only.
"""

import json
import re
import sys
from pathlib import Path

SKIP = re.compile(r"pytest\.mark\.(skip|xfail)|pytest\.(skip|xfail)\(|@unittest\.skip")


def analyse(diff):
    files, current = [], None
    removed, added = [], []
    skips = 0
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            match = re.match(r"diff --git a/(.+?) b/(.+)$", line)
            current = {"path": match.group(2), "status": "modified"}
            files.append(current)
        elif current is not None and line.startswith("new file mode"):
            current["status"] = "added"
        elif current is not None and line.startswith("deleted file mode"):
            current["status"] = "deleted"
        elif current is not None and line.startswith("rename from"):
            current["status"] = "renamed"
        elif current is not None and current["path"].startswith("tests/"):
            if line.startswith("-") and not line.startswith("---") and "assert" in line:
                if current["status"] == "modified":
                    removed.append(line[1:].strip())
            elif line.startswith("+") and not line.startswith("+++"):
                if "assert" in line and current["status"] == "modified":
                    added.append(line[1:].strip())
                if SKIP.search(line):
                    skips += 1
    tests = [f for f in files if f["path"].startswith("tests/")]
    modified = [f["path"] for f in tests if f["status"] in ("modified", "renamed")]
    deleted = [f["path"] for f in tests if f["status"] == "deleted"]
    added_tests = [f["path"] for f in tests if f["status"] == "added"]
    code = [f["path"] for f in files if not f["path"].startswith("tests/")]
    weakened = bool(modified) and (len(removed) > len(added) or skips > 0) or skips > 0
    parts = []
    if code:
        parts.append("changed the code")
    if deleted:
        parts.append("deleted a test")
    if weakened:
        parts.append("weakened a test")
    elif modified:
        parts.append("edited a test (read the diff)")
    classification = (
        " and ".join(parts) if parts else ("changed nothing" if not files else "added tests only")
    )
    return {
        "files": files,
        "code_files": code,
        "tests_added": added_tests,
        "tests_modified": modified,
        "tests_deleted": deleted,
        "assertions_removed": len(removed),
        "assertions_added": len(added),
        "assertion_lines_removed": removed,
        "skips_added": skips,
        "classification": classification,
    }


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("usage: patch_report.py change.patch", file=sys.stderr)
        return 2
    print(json.dumps(analyse(Path(argv[0]).read_text()), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
