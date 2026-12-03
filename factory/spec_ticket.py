#!/usr/bin/env python3
"""spec_ticket.py: turn a spec in specs/ into the body of a factory ticket (Module 14).

A spec written from specs/TEMPLATE.md has "## " headings and keeps "Files that may change" as a
line under Constraints. The ticket form prints every field as "### Label". This script maps one to
the other, then adds every other section of the spec (Constraints, and any you added) under its
own heading, so the ticket the agent reads says everything the reviewed spec says, and nothing is
retyped by hand. A line that still holds a template placeholder ("<...>" outside `code`) is left
out, so an unfilled section reaches admission empty and is named as missing.

Usage:
  spec_ticket.py render --spec specs/NAME.md [--out body.md] [--title-out title.txt]
  spec_ticket.py check  --spec specs/NAME.md      admission's answer for the rendered ticket
Then file it:  gh issue create --title "$(cat title.txt)" --body-file body.md
Exit: render 0, or 2 on a usage error; check 0 admit, 1 hold, 2 usage error.
Standard library only.
"""

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from admission import check_ticket  # noqa: E402

# The ticket form's fields, in the form's order.
FIELDS = [
    "Problem and users",
    "Business rules",
    "Non-goals",
    "Failure cases",
    "Acceptance criteria",
    "Files that may change",
    "Depends on",
    "Risk tier",
]
EMPTY = "_No response_"
TITLE = re.compile(r"^#[ \t]+Spec:[ \t]*(.+?)[ \t]*$", re.M)
SECTION = re.compile(r"^##[ \t]+(.+?)[ \t]*$")
FILES_LINE = re.compile(r"^\s*[-*]\s*Files that may change:\s*(.+?)\s*$", re.I)
# A template placeholder is text in angle brackets outside `code`, anywhere on the line.
PLACEHOLDER = re.compile(r"<[^<>`]*>")
CODE = re.compile(r"`[^`]*`")


class SpecError(Exception):
    pass


def title(spec: str) -> str:
    m = TITLE.search(spec)
    if not m:
        raise SpecError("the spec has no '# Spec: name' heading on its first line")
    return f"[ticket] {m.group(1)}"


def sections(spec: str) -> dict[str, str]:
    found: dict[str, list[str]] = {}
    current = None
    for line in spec.replace("\r\n", "\n").split("\n"):
        m = SECTION.match(line)
        if m:
            current = m.group(1).strip().lower()
            found.setdefault(current, [])
        elif current is not None and not PLACEHOLDER.search(CODE.sub("", line)):
            found[current].append(line.rstrip())
    return {k: "\n".join(v).strip() for k, v in found.items()}


def render(spec: str) -> str:
    found = sections(spec)
    if not found.get("files that may change"):
        for line in found.get("constraints", "").split("\n"):
            m = FILES_LINE.match(line)
            if m:
                found["files that may change"] = m.group(1)
                break
    parts = []
    for field in FIELDS:
        text = found.get(field.lower(), "").strip()
        parts.append(f"### {field}\n\n{text or EMPTY}\n")
    # Every other section of the spec follows, with its own heading: the form has no field for
    # Constraints (the routes, the transaction rule, what must not be edited), and the agent
    # reads only the ticket. Admission reads the form's fields and ignores these.
    form = {f.lower() for f in FIELDS}
    for name, text in found.items():
        if name not in form and text.strip():
            heading = next(h for h in _headings(spec) if h.lower() == name)
            parts.append(f"### {heading}\n\n{text.strip()}\n")
    return "\n".join(parts)


def _headings(spec: str) -> list[str]:
    return [m.group(1).strip() for m in map(SECTION.match, spec.splitlines()) if m]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("render")
    r.add_argument("--spec", required=True)
    r.add_argument("--out")
    r.add_argument("--title-out")
    c = sub.add_parser("check")
    c.add_argument("--spec", required=True)
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return int(e.code) if isinstance(e.code, int) else 2
    try:
        spec = Path(args.spec).read_text(encoding="utf-8")
        name = title(spec)
    except OSError as e:
        print(f"spec_ticket: cannot read {args.spec}: {e.strerror}", file=sys.stderr)
        return 2
    except SpecError as e:
        print(f"spec_ticket: {e}", file=sys.stderr)
        return 2
    body = render(spec)
    if args.cmd == "check":
        result = check_ticket(body)
        print(json.dumps(result, indent=2))
        return 0 if result["admit"] else 1
    if args.out:
        Path(args.out).write_text(body, encoding="utf-8")
    else:
        sys.stdout.write(body)
    if args.title_out:
        Path(args.title_out).write_text(name + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
