#!/usr/bin/env python3
"""Check the format of docs/lessons-learned.md, the repository's memory of what went wrong.

usage: uv run python factory/check_lessons.py [file]      (default: docs/lessons-learned.md)
exit:  0 every entry is well formed, 1 problems found, 2 the file is missing

An entry is a heading `## YYYY-MM-DD title` followed by three lines:
  - What happened: ...
  - Enforced by: <path of a check that exists in this repository> | advisory
  - Commit: <hex hash> | pending

What this checks: the shape. Each lesson names the check that now enforces it, or admits it is
advisory, so prose-only lessons are visible and can be counted.

What it cannot check: who wrote an entry or whether it is true. A memory file that agents can
write freely is a place to plant instructions that later runs will trust. The control is that the
file changes only through a reviewed pull request, and that is a repository setting, not a script.

Standard library only.
"""

import re
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

HEADING = re.compile(r"^## (\S+)(?:\s+(.*))?$")
FIELD = re.compile(r"^- (What happened|Enforced by|Commit):\s*(.*)$")
COMMIT = re.compile(r"^([0-9a-f]{7,40}|pending)$")
REQUIRED = ["What happened", "Enforced by", "Commit"]


@dataclass(frozen=True)
class Problem:
    line: int
    message: str


def split_entries(text):
    """Return [(line_number, date_text, title, {field: value})] for each ## heading."""
    entries = []
    in_fence = False
    for number, line in enumerate(text.splitlines(), start=1):
        if line.startswith("```"):
            in_fence = not in_fence  # the format example in the file is not an entry
        if in_fence:
            continue
        heading = HEADING.match(line)
        if heading:
            entries.append((number, heading.group(1), (heading.group(2) or "").strip(), {}))
            continue
        field = FIELD.match(line)
        if field and entries:
            entries[-1][3][field.group(1)] = field.group(2).strip()
    return entries


def check(text, root):
    root = Path(root)
    problems = []
    for line, date_text, title, fields in split_entries(text):
        try:
            date.fromisoformat(date_text)
        except ValueError:
            problems.append(Problem(line, f"heading needs a date as YYYY-MM-DD, got '{date_text}'"))
        if not title:
            problems.append(Problem(line, "heading needs a title after the date"))
        for name in REQUIRED:
            if name not in fields:
                problems.append(Problem(line, f"missing the '{name}' line"))
        if "What happened" in fields and not fields["What happened"]:
            problems.append(Problem(line, "'What happened' is empty"))
        enforced = fields.get("Enforced by")
        if enforced is not None and enforced != "advisory" and not (root / enforced).exists():
            message = f"'Enforced by' names {enforced}, which does not exist (or write advisory)"
            problems.append(Problem(line, message))
        if "Commit" in fields and not COMMIT.match(fields["Commit"]):
            got = fields["Commit"]
            problems.append(Problem(line, f"'Commit' must be a hex hash or pending, got '{got}'"))
    return problems


def main(argv):
    path = Path(argv[0] if argv else "docs/lessons-learned.md")
    if not path.is_file():
        print(f"check_lessons: no such file: {path}", file=sys.stderr)
        return 2
    text = path.read_text()
    problems = check(text, Path.cwd())
    for p in problems:
        print(f"{path.as_posix()}:{p.line} {p.message}")
    entries = split_entries(text)
    advisory = sum(1 for e in entries if e[3].get("Enforced by") == "advisory")
    print(f"check_lessons: {len(entries)} entries, {advisory} advisory, {len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
