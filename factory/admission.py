#!/usr/bin/env python3
"""admission.py: decide whether a ticket may be built, with no agent and no usage.

Input: the body of a GitHub issue created from factory-ticket.yml. A form renders each field as
"### Field label", a blank line, then the answer ("_No response_" when an optional field is empty).
Output: {"admit": bool, "risk_tier": "low"|"medium"|"high"|None, "missing": [...], "reasons": [...]}

Command line:  python factory/admission.py --body-file body.md
Exit codes:    0 admit, 1 hold (the JSON says why), 2 usage error.

Module 14: two acceptance criteria that say "shall" and "shall not" for the same trigger and verb
hold the ticket (find_contradictions), unless the "shall not" is plainly about someone or
something else than the "shall". That is the only contradiction admission can see. A ticket or a
criterion beyond a fixed size is held with its own reason (it is never matched against the
patterns), and text of the ticket that a reason repeats is put in a code span.

Admission says a ticket MAY be built. It never starts a build: a maintainer still decides.
Standard library only.
"""

import argparse
import json
import re
import sys

# Sections the ticket must have, by the label the issue form prints.
REQUIRED = [
    "Problem and users",
    "Business rules",
    "Non-goals",
    "Acceptance criteria",
    "Files that may change",
    "Risk tier",
]
MIN_CRITERIA = 3
# Sections where one meaningful item is a normal answer ("README.md", "Dockerfile", one non-goal).
# The others (problem, rules, criteria) must say something: at least three words.
SHORT_OK = {"Non-goals", "Files that may change"}
TIERS = ("low", "medium", "high")
# Anyone can open an issue on a public repository, and every pattern below can take a long time on
# a long line. Past these sizes the ticket is held for a person and nothing is matched.
MAX_BODY = 20_000
MAX_CRITERION = 2_000
UNIVERSAL = {"any", "anyone", "anybody", "nobody", "everyone", "everybody", "anything", "all"}
ARTICLES = {"a", "an", "the"}

# Text that fills a box without saying anything. GitHub inserts the first for an empty field.
PLACEHOLDERS = {"_no response_", "no response", "tbd", "todo", "n/a", "na", "none", "-", "?"}

HEADING = re.compile(r"^###[ \t]+(.+?)[ \t]*$")
# A list item: "- x", "* x", "1. x", "1) x", optionally "- [ ] x".
ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?(.*\S)\s*$")
# A line that only labels a group ("**EARS statements**", "Examples:") is not a criterion.
GROUP_LABEL = re.compile(r"^\s*(?:\*\*[^*]+\*\*|__[^_]+__|[^.!?]*:)\s*$")

GIVEN_WHEN_THEN = re.compile(r"\bgiven\b.+\bwhen\b.+\bthen\b", re.IGNORECASE | re.DOTALL)
# EARS: "When/While/If/Where ... <subject> shall <response>" or "The <subject> shall <response>".
EARS = re.compile(
    r"\b(?:the|a|an)\b[^.]*?\bshall\b\s+\S+|\b(?:when|while|if|where)\b.+\bshall\b\s+\S+",
    re.IGNORECASE | re.DOTALL,
)


def parse_sections(body: str | None) -> dict[str, str]:
    """Split the body at '### Label' lines. Keys are lower-cased labels."""
    text = (body or "").replace("\r\n", "\n").replace("\r", "\n")
    sections: dict[str, list[str]] = {}
    current = None
    for line in text.split("\n"):
        m = HEADING.match(line)
        if m:
            current = m.group(1).strip().lower()
            sections.setdefault(current, [])
        elif current is not None:
            sections[current].append(line.rstrip())
    return {k: "\n".join(v).strip() for k, v in sections.items()}


def is_trivial(text: str) -> bool:
    """Empty, a placeholder, or too short to carry a rule (fewer than 3 words)."""
    t = text.strip()
    if t.lower() in PLACEHOLDERS:
        return True
    return len(re.findall(r"\w+", t)) < 3


def has_content(text: str) -> bool:
    """One meaningful item is enough: not a placeholder, and a word of at least 3 characters."""
    t = text.strip()
    if t.lower() in PLACEHOLDERS:
        return False
    return any(len(w) >= 3 for w in re.findall(r"[\w.]+", t))


def looks_like_one_line_request(body: str | None) -> bool:
    """A body of one or two plain lines, with no markdown heading, is a request, not a document."""
    lines = [ln for ln in (body or "").splitlines() if ln.strip()]
    return len(lines) <= 2 and not any(ln.lstrip().startswith("#") for ln in lines)


def split_criteria(text: str) -> list[str]:
    """One string per criterion. List items win; without a list, each non-empty line is one."""
    lines = [ln for ln in text.split("\n")]
    items: list[str] = []
    saw_list = any(ITEM.match(ln) for ln in lines)
    for ln in lines:
        if not ln.strip():
            continue
        m = ITEM.match(ln)
        if m:
            items.append(m.group(1).strip())
        elif GROUP_LABEL.match(ln):
            continue
        elif saw_list and items:
            items[-1] += " " + ln.strip()  # a wrapped line belongs to the item above it
        elif not saw_list:
            items.append(ln.strip())
    return items


def is_checkable(criterion: str) -> bool:
    c = criterion.strip()
    return bool(GIVEN_WHEN_THEN.search(c) or EARS.search(c))


# Module 14: "When <trigger>, the system shall [not] <verb> ...", in EARS or inside a
# Given-When-Then criterion. Two criteria with the same trigger and the same verb, one with
# "shall" and one with "shall not", cannot both pass. Admission cannot judge meaning: this is the
# one written shape it can see. A contradiction written any other way is for the spec's reviewers.
SHALL = re.compile(
    r"(?P<trigger>\b(?:given|when|if|while|where)\b.*?),\s*(?:then\s+)?(?:the\s+)?system\s+"
    r"shall\s+(?P<neg>not\s+)?(?P<verb>[a-z]+)(?P<rest>[^.;\n]*)",
    re.IGNORECASE | re.DOTALL,
)


def _trigger_key(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def _quote(text: str, limit: int = 160) -> str:
    """Text from the ticket, for a comment other people read: one line, in a code span, with no
    backtick that could end the span, so a mention or a link in it stays inert."""
    flat = " ".join(str(text).replace("`", "'").split())
    if len(flat) > limit:
        flat = flat[: limit - 3] + "..."
    return f"`{flat}`"


def _same_object(shall_rest: str, not_rest: str) -> bool:
    """Do "shall X ..." and "shall not X ..." speak of the same thing? Yes when the negative has no
    object or a universal one ("any waiting learner", "anyone"), or both say the same words."""
    neg = re.findall(r"[a-z0-9]+", not_rest.lower())
    if not neg or neg[0] in UNIVERSAL:
        return True
    keep = lambda words: [w for w in words if w not in ARTICLES]  # noqa: E731
    return keep(neg) == keep(re.findall(r"[a-z0-9]+", shall_rest.lower()))


def find_contradictions(criteria: list[str]) -> list[dict]:
    """Pairs of criteria (numbered from 1) that say shall and shall not for one trigger and verb."""
    statements = []
    for number, criterion in enumerate(criteria, start=1):
        m = SHALL.search(criterion)
        if m:
            key = _trigger_key(m.group("trigger"))
            readable = " ".join(m.group("trigger").split()[1:]).rstrip(" ,").lower()
            readable = re.sub(r"\s+([,.;:])", r"\1", " ".join(readable.split()))
            statements.append(
                (
                    number,
                    key,
                    readable,
                    m.group("verb").lower(),
                    bool(m.group("neg")),
                    m.group("rest"),
                )
            )
    found = []
    for i, (n1, key1, text1, verb1, neg1, rest1) in enumerate(statements):
        for n2, key2, _text2, verb2, neg2, rest2 in statements[i + 1 :]:
            if key1 == key2 and verb1 == verb2 and neg1 != neg2:
                shall_rest, not_rest = (rest2, rest1) if neg1 else (rest1, rest2)
                if not _same_object(shall_rest, not_rest):
                    continue
                found.append({"first": n1, "second": n2, "trigger": text1, "verb": verb1})
    return found


def parse_tier(text: str) -> str | None:
    words = re.findall(r"[a-z]+", text.lower())
    return words[0] if words and words[0] in TIERS else None


def duplicate_labels(body: str | None) -> list[str]:
    seen: set[str] = set()
    twice: list[str] = []
    for line in (body or "").replace("\r\n", "\n").split("\n"):
        m = HEADING.match(line)
        if m:
            label = m.group(1).strip()
            if label.lower() in seen and label not in twice:
                twice.append(label)
            seen.add(label.lower())
    return twice


def check_ticket(body: str | None) -> dict:
    if len(body or "") > MAX_BODY:
        return {
            "admit": False,
            "risk_tier": None,
            "missing": [],
            "reasons": [
                f"the ticket is too long to check (over {MAX_BODY} characters). Shorten it, or "
                "have a person read it."
            ],
        }
    sections = parse_sections(body)
    missing: list[str] = []
    reasons: list[str] = []

    if not sections:
        if looks_like_one_line_request(body):
            reasons.append(
                "no ticket sections found: this looks like a one-line request, not a ticket. "
                "Use the Factory ticket form and fill in every section."
            )
        else:
            reasons.append(
                "no form sections found: admission reads tickets created with the factory "
                "ticket form (### headings). A spec or pointer file is given to the wrapper "
                "by a maintainer; it does not pass through admission."
            )

    for name in REQUIRED:
        text = sections.get(name.lower(), "")
        empty = not has_content(text) if name in SHORT_OK else is_trivial(text)
        if empty:
            missing.append(name)
    # A tier is one word, so it escapes the "3 words" test; judge it by its own rule below.
    tier_text = sections.get("risk tier", "")
    tier = parse_tier(tier_text)
    if "Risk tier" in missing and tier is not None:
        missing.remove("Risk tier")
    if tier is None and "Risk tier" not in missing:
        missing.append("Risk tier")
    if tier is None and tier_text.strip() and tier_text.strip().lower() not in PLACEHOLDERS:
        reasons.append(
            f"risk tier not recognised: {tier_text.strip()!r} (choose low, medium or high)"
        )
    missing.sort(key=REQUIRED.index)

    if "Acceptance criteria" not in missing:
        criteria = split_criteria(sections["acceptance criteria"])
        if len(criteria) < MIN_CRITERIA:
            reasons.append(
                f"need at least {MIN_CRITERIA} acceptance criteria, found {len(criteria)}"
            )
        short = [c if len(c) <= MAX_CRITERION else "" for c in criteria]
        for number, (c, kept) in enumerate(zip(criteria, short, strict=True), start=1):
            if not kept:
                reasons.append(
                    f"criterion {number} is too long to check (over {MAX_CRITERION} characters)"
                )
            elif not is_checkable(c):
                reasons.append(
                    "criterion is not in a checkable form (Given-When-Then or 'shall'): "
                    f"{_quote(c)}"
                )
        for c in find_contradictions(short):
            reasons.append(
                f"criteria {c['first']} and {c['second']} contradict each other: when "
                f"{_quote(c['trigger'])}, one says the system shall {c['verb']} and the other "
                "says it shall not. Both cannot pass. A person decides which one holds and "
                "edits the ticket."
            )

    for label in duplicate_labels(body):
        reasons.append(
            f"the field {_quote(label)} appears twice in the ticket: the first one counts, and a "
            "person must remove the other"
        )

    if tier == "high":
        reasons.append("risk tier high: a human decides, whatever the quality of the ticket")

    admit = not missing and not reasons
    return {"admit": admit, "risk_tier": tier, "missing": missing, "reasons": reasons}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Decide whether a ticket may be built.")
    parser.add_argument("--body-file", required=True, help="file holding the issue body")
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:  # argparse exits 2 on bad usage; keep that, it is our contract
        return int(e.code) if isinstance(e.code, int) else 2
    try:
        with open(args.body_file, "rb") as f:
            body = f.read().decode("utf-8", errors="replace")
    except OSError as e:
        print(f"admission: cannot read {args.body_file}: {e.strerror}", file=sys.stderr)
        return 2
    result = check_ticket(body)
    print(json.dumps(result, indent=2))
    return 0 if result["admit"] else 1


if __name__ == "__main__":
    sys.exit(main())
