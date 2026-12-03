#!/usr/bin/env python3
"""spec_ticket.py: turn a spec in specs/ into the body of a factory ticket (Module 14).

A spec written from specs/TEMPLATE.md has "## " headings and keeps "Files that may change" as a
line under Constraints. The ticket form prints every field as "### Label". This script maps one to
the other, then adds every other section of the spec (Constraints, and any you added) under its
own heading, so the ticket the agent reads says everything the reviewed spec says, and nothing is
retyped by hand. A line that is still the template's own placeholder (its whole value is
"<...>", or it is the "Given <...>, when <...>" skeleton) is left out, so an unfilled section
reaches admission empty and is named as missing. Every line left out is listed on stderr, and
`render` refuses (exit 1) when a left-out line is under Constraints or holds an /api/ path, so a
route or a "must not" rule can never disappear quietly. Ordinary text with "<...>" in it (such as
`answers 200 with <booking, promoted>`) is kept, with the brackets put in code so they show.

Usage:
  spec_ticket.py render --spec specs/NAME.md [--out body.md] [--title-out title.txt]
                        [--allow-dropped]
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
# Text in angle brackets outside `code`.
PLACEHOLDER = re.compile(r"<[^<>`]*>")
CODE = re.compile(r"`[^`]*`")
HEADING = re.compile(r"^\s{0,3}#{1,6}[ \t]+(.+?)[ \t]*$")
MARKER = re.compile(r"^\s*(?:[-*]|\d+[.)])?\s*")
LABEL = re.compile(r"^[A-Za-z][A-Za-z '-]{0,40}:\s*")
SKELETON_WORDS = {"given", "when", "then", "check", "the", "system", "shall", "and", "or", "a"}


class SpecError(Exception):
    pass


def title(spec: str) -> str:
    m = TITLE.search(spec)
    if not m:
        raise SpecError("the spec has no '# Spec: name' heading on its first line")
    return f"[ticket] {m.group(1)}"


def is_template_line(line: str) -> bool:
    """True when the line is the template's own placeholder, not text a person wrote."""
    bare = CODE.sub("", line)
    if not PLACEHOLDER.search(bare):
        return False
    if "|" in bare:  # a table row: any cell that is only a placeholder
        cells = [c.strip() for c in bare.strip().strip("|").split("|")]
        if any(PLACEHOLDER.fullmatch(c) for c in cells):
            return True
    value = LABEL.sub("", MARKER.sub("", bare, count=1), count=1).strip()
    if PLACEHOLDER.fullmatch(value):
        return True
    residue = re.sub(r"[^A-Za-z]+", " ", PLACEHOLDER.sub(" ", bare)).lower().split()
    return bool(residue) and all(word in SKELETON_WORDS for word in residue)


def _show_brackets(line: str) -> str:
    """Put <...> outside code into code, so it shows on the ticket instead of vanishing."""
    parts = re.split(r"(`[^`]*`)", line)
    return "".join(
        part if part.startswith("`") else PLACEHOLDER.sub(lambda m: f"`{m.group(0)}`", part)
        for part in parts
    )


def read_sections(spec: str):
    """(sections, dropped): `dropped` is [(section, line)] of template lines that were left out."""
    found: dict[str, list[str]] = {}
    dropped: list[tuple[str, str]] = []
    current = None
    for line in spec.replace("\r\n", "\n").split("\n"):
        m = SECTION.match(line)
        if m:
            current = m.group(1).strip().lower()
            found.setdefault(current, [])
        elif current is not None:
            heading = HEADING.match(line)
            if heading:  # a heading typed inside a section must not look like a form field
                line = f"**{heading.group(1)}**"
            if is_template_line(line):
                dropped.append((current, line.strip()))
            else:
                found[current].append(_show_brackets(line.rstrip()))
    return {k: "\n".join(v).strip() for k, v in found.items()}, dropped


def sections(spec: str) -> dict[str, str]:
    return read_sections(spec)[0]


def refusals(dropped):
    """The left-out lines that must stop the render: a rule or a route went missing."""
    return [
        (name, line)
        for name, line in dropped
        if name == "constraints" or "/api/" in line or "must not" in line.lower()
    ]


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
    for sp in (r, c):
        sp.add_argument(
            "--allow-dropped",
            action="store_true",
            help="go on although a Constraints line or a route line was left out as a placeholder",
        )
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
    dropped = read_sections(spec)[1]
    for name, line in dropped:
        print(f"spec_ticket: left out (a placeholder) under '{name}': {line}", file=sys.stderr)
    stop = refusals(dropped)
    if stop and not args.allow_dropped:
        print(
            "spec_ticket: refused: a line under Constraints, or one with a route or a 'must not' "
            "rule, was left out as a template placeholder. Put real text in it, put its angle "
            "brackets in `code`, or run again with --allow-dropped if it is meant to go.",
            file=sys.stderr,
        )
        return 1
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
