#!/usr/bin/env python3
"""diffparse.py: read a unified diff into files, statuses and numbered lines.

Everything that judges a diff reads it through this parser: the quote filter in verdict.py, the risk
tier, the description check and the rework guard. Standard library only.

parse(text) returns a list of dicts, one per file:
  path       the path after the change (for a deletion, the path that was deleted)
  old_path   the path before the change (same as path unless renamed)
  status     A added, M modified, D deleted, R renamed, ? a header this parser cannot read
  added      {new line number: text} for lines the change adds
  context    {new line number: text} for unchanged lines shown around a change
  removed    {old line number: text} for lines the change removes
"""

import re
import sys

HEADER = re.compile(r"^diff --git a/(.*) b/(.*)$")
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def parse(text):
    files = []
    current = None
    old_no = new_no = 0
    old_left = new_left = 0
    for line in (text or "").splitlines():
        in_hunk = current is not None and (old_left > 0 or new_left > 0)
        if in_hunk:
            tag, body = line[:1], line[1:]
            if tag == "+":
                current["added"][new_no] = body
                new_no += 1
                new_left -= 1
                continue
            if tag == "-":
                current["removed"][old_no] = body
                old_no += 1
                old_left -= 1
                continue
            if tag == " " or line == "":
                current["context"][new_no] = body
                old_no += 1
                new_no += 1
                old_left -= 1
                new_left -= 1
                continue
            if tag == "\\":
                continue
        match = HEADER.match(line)
        if match:
            current = {
                "path": match.group(2),
                "old_path": match.group(1),
                "status": "M",
                "added": {},
                "context": {},
                "removed": {},
            }
            files.append(current)
            old_left = new_left = 0
            continue
        if line.startswith("diff --git "):
            # Git quotes unusual names, and this parser does not unquote them. Keep the file, under
            # its raw header, so that nothing is missed: risk.py puts such a path in tier high.
            raw = line[len("diff --git ") :]
            current = {"path": raw, "old_path": raw, "status": "?"}
            current |= {"added": {}, "context": {}, "removed": {}}
            files.append(current)
            old_left = new_left = 0
            continue
        if current is None:
            continue
        if line.startswith("new file mode"):
            current["status"] = "A"
        elif line.startswith("deleted file mode"):
            current["status"] = "D"
        elif line.startswith("rename from "):
            current["status"] = "R"
            current["old_path"] = line[len("rename from ") :]
        elif line.startswith("rename to "):
            current["path"] = line[len("rename to ") :]
        else:
            hunk = HUNK.match(line)
            if hunk:
                old_no = int(hunk.group(1))
                new_no = int(hunk.group(3))
                old_left = int(hunk.group(2) if hunk.group(2) is not None else 1)
                new_left = int(hunk.group(4) if hunk.group(4) is not None else 1)
    return files


def all_paths(files):
    """Every path a change touches, including the old end of a rename."""
    seen = []
    for f in files:
        for p in (f["path"], f["old_path"]):
            if p and p not in seen:
                seen.append(p)
    return seen


if __name__ == "__main__":
    import json

    json.dump(parse(sys.stdin.read()), sys.stdout, indent=1)
