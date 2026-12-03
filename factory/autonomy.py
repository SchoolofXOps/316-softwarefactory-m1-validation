#!/usr/bin/env python3
"""autonomy.py: what the factory may do on its own, read from factory/autonomy.yaml.

The file grants a level per task class and risk tier. The levels, lowest first:

  observe  read and report: a label, a comment, a ticket. No change is proposed.
  propose  open a draft pull request for a person to finish.
  patch    open a pull request that is ready for review. A person merges it.
  repair   also fix its own pull request when a gate or the review says no. A person merges it.
  merge    merge without a person's review, when every gate is green and the merge policy agrees.

Every grant carries a written reason, who approved it (a GitHub login) and when.

Fail closed, everywhere:
  - The file is read by a strict reader of a small YAML subset (mappings and one-line scalars,
    comments). A tab, an anchor, a tag, a flow or block value, a list, a duplicate key, a second
    document or odd indentation makes the whole file unreadable: every class is `observe`.
  - A class, tier, level or key this code does not know, and a grant without a reason, an approver
    or a date, count as `observe`, and are reported.

What the file cannot change, whatever it says:
  - RECOGNISED: only a class the factory can recognise from the change itself (not from a label
    anyone can add) may reach `merge`. Today that is `dependency-update` (factory/dep_update.py).
    Any other class stops at `repair`.
  - Provenance: `merge` counts only if the last change to the file came through a pull request a
    code owner approved at its final commit (factory/autonomy_events.py collects that). Without it,
    `merge` counts as `repair`.
  - Demotions: a revert of an autonomous merge (or an incident linked to one) within the window
    writes a demotion record, a commit status that cannot be deleted, on the commit that holds the
    grant. Records only lower a level. A record applies to the grant with the same `approved_at`,
    so the only way back up is a new grant, which is a new reviewed pull request. An unreadable
    record counts as `observe`.
  - never_merge(): instruction files, factory policy and protected paths never merge without a
    person, and neither does high tier. The one exception is `uv.lock` at the root for a
    recognised dependency update, whose content factory/dep_update.py has checked line by line.

Usage:
  autonomy.py check  [--file F]                      exit 1 if the file has any error
  autonomy.py show   [--file F] [--live F]           the table: granted and effective levels
  autonomy.py level  --class C --tier T [--file F] [--live F]    prints JSON
  autonomy.py promote --class C --tier T --level L --reason R --by LOGIN --at WHEN [--file F]
                                                     a level higher than the file's
  autonomy.py grant   (same arguments)               any valid level, with a new date
Standard library only.
"""

import argparse
import json
import re
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import protected_paths  # noqa: E402

FILE = Path(__file__).resolve().parent / "autonomy.yaml"
LADDER = ("observe", "propose", "patch", "repair", "merge")
TIERS = ("low", "medium", "high")
TASK_CLASSES = (
    "dependency-update",
    "docs",
    "bug-fix",
    "feature",
    "ratchet",
    "retro",
    "explore",
)
# A class the factory recognises from the change itself. Only these may reach `merge`.
RECOGNISED = ("dependency-update",)
# The one protected path a recognised class may change, and the class it belongs to.
OWN_FILE = {"dependency-update": "uv.lock"}
GRANT_KEYS = ("level", "reason", "approved_by", "approved_at")
MIN_REASON = 20
MAX_REASON = 200
# What `grant` accepts in a reason: no quote, backslash, backtick, dollar sign or @ (it would
# notify someone), no control character. Longer and shorter reasons are refused too.
GRANT_REASON = re.compile(r"[A-Za-z0-9 .,;:()/_+=#%'!?-]+")
LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
WHEN = re.compile(r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?Z)?")
DEFAULT_AUDIT_EVERY = 5
DEFAULT_WINDOW = 7 * 86400
DEMOTION_CONTEXT = "factory/autonomy-demotion"


def rank(level):
    return LADDER.index(level) if level in LADDER else 0


def lower(a, b):
    """The lower of two levels; anything not on the ladder is observe."""
    a = a if a in LADDER else "observe"
    b = b if b in LADDER else "observe"
    return a if rank(a) <= rank(b) else b


def one_below(level):
    return LADDER[max(rank(level) - 1, 0)] if level in LADDER else "observe"


# --- the strict reader --------------------------------------------------------------------------


class ParseError(ValueError):
    pass


KEY_LINE = re.compile(r"^([a-z0-9][a-z0-9_-]*):(?:[ ]+(.*))?$")
SPECIAL = {
    "&": "an anchor",
    "*": "an anchor alias",
    "!": "a tag",
    "{": "a flow mapping",
    "[": "a flow sequence",
    "|": "a block scalar",
    ">": "a block scalar",
    "@": "a reserved character",
    "`": "a reserved character",
    "%": "a directive",
}


def _quoted(rest, no):
    quote = rest[0]
    out, i = [], 1
    while i < len(rest):
        ch = rest[i]
        if quote == '"' and ch == "\\":
            if i + 1 < len(rest) and rest[i + 1] in '"\\':
                out.append(rest[i + 1])
                i += 2
                continue
            raise ParseError(f'line {no}: only \\" and \\\\ may be escaped in a quoted value')
        if ch == quote:
            if quote == "'" and rest[i + 1 : i + 2] == "'":
                out.append("'")
                i += 2
                continue
            tail = rest[i + 1 :]
            if tail.strip() and not re.match(r"^\s+#", tail):
                raise ParseError(f"line {no}: text after the closing quote")
            return "".join(out)
        out.append(ch)
        i += 1
    raise ParseError(f"line {no}: a quote that is not closed")


def _scalar(rest, no):
    if rest is None or rest == "" or rest.startswith("#"):
        return None
    if rest[0] in "\"'":
        return _quoted(rest, no)
    if rest[0] in SPECIAL:
        raise ParseError(f"line {no}: {SPECIAL[rest[0]]} is not allowed")
    value = re.split(r"\s+#", rest, maxsplit=1)[0].strip()
    if ": " in value or value.endswith(":"):
        raise ParseError(f"line {no}: a plain value may not contain ': '")
    return int(value) if value.isdigit() else value


def _items(text):
    items = []
    for no, raw in enumerate(text.split("\n"), 1):
        if "\t" in raw:
            raise ParseError(f"line {no}: a tab character")
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped in ("---", "...") or stripped.startswith(("--- ", "%")):
            raise ParseError(f"line {no}: a document marker or directive")
        if stripped == "-" or stripped.startswith("- "):
            raise ParseError(f"line {no}: a list item")
        match = KEY_LINE.match(stripped)
        if not match:
            raise ParseError(f"line {no}: not a 'key: value' line")
        indent = len(raw) - len(raw.lstrip(" "))
        items.append((no, indent, match.group(1), _scalar(match.group(2), no)))
    return items


def _build(items, i, indent, path, spans):
    node = {}
    while i < len(items):
        no, ind, key, value = items[i]
        if ind < indent:
            break
        if ind > indent:
            raise ParseError(f"line {no}: unexpected indentation")
        if key in node:
            raise ParseError(f"line {no}: duplicate key {key!r}")
        if value is None and i + 1 < len(items) and items[i + 1][1] > ind:
            if items[i + 1][1] != ind + 2:
                raise ParseError(f"line {items[i + 1][0]}: indentation must be two spaces")
            first = items[i + 1][0]
            node[key], i = _build(items, i + 1, ind + 2, path + (key,), spans)
            spans[path + (key,)] = (first, items[i - 1][0])
        else:
            node[key] = {} if value is None else value
            i += 1
    return node, i


def _parse(text):
    items = _items(text)
    if not items:
        raise ParseError("the file is empty")
    if items[0][1] != 0:
        raise ParseError(f"line {items[0][0]}: unexpected indentation")
    spans = {}
    tree, i = _build(items, 0, 0, (), spans)
    if i != len(items):
        raise ParseError(f"line {items[i][0]}: unexpected indentation")
    return tree, spans


def parse(text):
    """The file as nested dicts (raises ParseError outside the subset)."""
    return _parse(text)[0]


# --- grants ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Grant:
    klass: str
    tier: str
    level: str
    reason: str
    approved_by: str
    approved_at: str
    span: tuple = (0, 0)


class Grants:
    def __init__(self, grants=None, errors=None):
        self._grants = dict(grants or {})
        self.errors = list(errors or [])

    def get(self, klass, tier):
        return self._grants.get((klass, tier))

    def all(self):
        return list(self._grants.values())


def _valid_when(value):
    if not isinstance(value, str) or not WHEN.fullmatch(value):
        return False
    try:
        fmt = "%Y-%m-%d" if len(value) == 10 else None
        if fmt:
            datetime.strptime(value, fmt)
        else:
            datetime.strptime(
                value.rstrip("Z") + ("" if value.count(":") == 2 else ":00"), "%Y-%m-%dT%H:%M:%S"
            )
    except ValueError:
        return False
    return True


def _grant(klass, tier, data, span):
    where = f"{klass}/{tier}"
    if not isinstance(data, dict):
        return None, [f"{where}: a grant must be a mapping"]
    problems = [f"{where}: unknown key {k!r}" for k in data if k not in GRANT_KEYS]
    level = data.get("level")
    if level not in LADDER:
        problems.append(f"{where}: unknown level {level!r}")
    reason = data.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        problems.append(f"{where}: missing reason")
    elif len(reason.strip()) < MIN_REASON:
        problems.append(f"{where}: the reason is too short (at least {MIN_REASON} characters)")
    who = data.get("approved_by")
    if not isinstance(who, str) or not LOGIN.fullmatch(who):
        problems.append(f"{where}: approved_by must be one GitHub login (got {who!r})")
    when = data.get("approved_at")
    if not _valid_when(when):
        problems.append(f"{where}: approved_at must be a date, YYYY-MM-DD[THH:MMZ] (got {when!r})")
    if problems:
        return None, problems
    return Grant(klass, tier, level, reason.strip(), who, when, span), []


def loads(text):
    try:
        tree, spans = _parse(text)
    except ParseError as error:
        return Grants(errors=[f"unreadable, every class counts as observe: {error}"])
    whole = []
    for key in tree:
        if key not in ("version", "classes"):
            whole.append(f"unknown top-level key {key!r}")
    if tree.get("version") != 1:
        whole.append("version must be 1")
    classes = tree.get("classes")
    if not isinstance(classes, dict):
        whole.append("classes must be a mapping")
    if whole:
        return Grants(errors=[f"every class counts as observe: {e}" for e in whole])
    grants, errors = {}, []
    for klass, tiers in classes.items():
        if klass not in TASK_CLASSES:
            errors.append(f"unknown class {klass!r}: ignored (observe)")
            continue
        if not isinstance(tiers, dict):
            errors.append(f"{klass}: must map tiers to grants")
            continue
        for tier, data in tiers.items():
            if tier not in TIERS:
                errors.append(f"{klass}: unknown tier {tier!r}: ignored (observe)")
                continue
            grant, problems = _grant(klass, tier, data, spans.get(("classes", klass, tier), (0, 0)))
            if problems:
                errors += [f"{p}: counts as observe" for p in problems]
            else:
                grants[(klass, tier)] = grant
    return Grants(grants, errors)


def load(path=FILE):
    try:
        text = Path(path).read_text()
    except (OSError, UnicodeDecodeError) as error:
        why = f"cannot read {path}: {type(error).__name__}; every class is observe"
        return Grants(errors=[why])
    return loads(text)


def granted(grants, klass, tier):
    grant = grants.get(klass, tier) if isinstance(grants, Grants) else None
    return grant.level if grant else "observe"


# --- demotion records -----------------------------------------------------------------------------

DEMOTION = re.compile(
    r"^demote (?P<klass>[a-z-]+) (?P<tier>[a-z]+) (?P<frm>[a-z]+)->(?P<to>[a-z]+) "
    r"grant=(?P<grant>\S+) pr=#(?P<pr>[1-9][0-9]{0,8})$"
)


def format_demotion(record):
    return (
        f"demote {record['class']} {record['tier']} {record['from']}->{record['to']} "
        f"grant={record['grant']} pr=#{record['pr']}"
    )


def _record_ok(record):
    return (
        isinstance(record, dict)
        and record.get("class") in TASK_CLASSES
        and record.get("tier") in TIERS
        and record.get("from") in LADDER
        and record.get("to") in LADDER
        and rank(record["to"]) < rank(record["from"])
        and _valid_when(record.get("grant"))
        and isinstance(record.get("pr"), int)
        and record["pr"] > 0
    )


BROKEN = re.compile(r"demote (?P<klass>[a-z-]+)(?: (?P<tier>[a-z]+))?\b")


def scope_of_unreadable(text):
    """(class, tier) that a demotion status that cannot be read still names, else None for each.

    A record that names a class is kept for that class (fail safe for what it names); one that
    names none is ignored and reported, so it cannot lower every class for ever.
    """
    match = BROKEN.match(str(text or ""))
    if not match or match["klass"] not in TASK_CLASSES:
        return None, None
    return match["klass"], match["tier"] if match["tier"] in TIERS else None


def parse_demotion(text):
    match = DEMOTION.match(str(text or ""))
    if not match:
        return None
    record = {
        "class": match["klass"],
        "tier": match["tier"],
        "from": match["frm"],
        "to": match["to"],
        "grant": match["grant"],
        "pr": int(match["pr"]),
    }
    return record if _record_ok(record) else None


# --- the effective level --------------------------------------------------------------------------


def effective(grants, klass, tier, live):
    """(level, notes): the granted level after the rules the file cannot change."""
    level = granted(grants, klass, tier)
    notes = []
    if level == "observe":
        return level, notes
    if klass not in RECOGNISED and rank(level) > rank("repair"):
        level = "repair"
        notes.append(
            f"the factory cannot recognise {klass} from the change itself, so it stops at repair"
        )
    live = live if isinstance(live, dict) else {}
    grant = grants.get(klass, tier)
    owners = live.get("owners") if isinstance(live.get("owners"), list) else []
    if level == "merge" and live.get("provenance_ok") is not True:
        level = "repair"
        notes.append(
            "merge counts only when the last change to factory/autonomy.yaml was approved by a "
            "code owner at its final commit; it was not shown, so this counts as repair"
        )
    elif level == "merge" and grant.approved_by.lower() not in {
        str(o).lower().lstrip("@") for o in owners
    }:
        level = "repair"
        notes.append(
            f"merge counts only when approved_by names a code owner of factory/autonomy.yaml; "
            f"{grant.approved_by} is not one, so this counts as repair"
        )
    for record in live.get("demotions") or []:
        if not _record_ok(record):
            named = record.get("class") if isinstance(record, dict) else None
            named = named if named in TASK_CLASSES else None
            when = (
                record.get("tier")
                if isinstance(record, dict) and record.get("tier") in TIERS
                else None
            )
            if named is None:
                notes.append("a demotion record that names no class could not be read: ignored")
            elif named == klass and when in (None, tier):
                notes.append(
                    f"a demotion record for {named} could not be read: observe until a "
                    "person checks it"
                )
                return "observe", notes
            continue
        if (record["class"], record["tier"], record["grant"]) != (klass, tier, grant.approved_at):
            continue
        before = level
        level = lower(level, record["to"])
        if level != before or record["to"] == level:
            notes.append(
                f"demoted to {record['to']} after #{record['pr']} was reverted or linked to an "
                f"incident; a new reviewed grant clears it"
            )
    return level, notes


def never_merge(paths, klass, tier):
    """Why this change may never merge without a person, whatever autonomy.yaml says ([] = none)."""
    reasons = []
    if tier not in ("low", "medium"):
        reasons.append(f"tier {tier}: a high-tier change always has a person")
    if not isinstance(paths, list) or not paths:
        reasons.append("the changed paths are not known")
        return reasons
    own = OWN_FILE.get(klass) if klass in RECOGNISED else None
    for path in paths:
        if not isinstance(path, str) or not path:
            reasons.append("a changed path could not be read")
        elif protected_paths.is_instructions(path):
            reasons.append(f"{path}: the factory's own instructions")
        elif own and path == own:
            continue
        elif protected_paths.is_protected(path):
            reasons.append(f"{path}: factory policy or a protected path")
    return reasons


# --- parameters -----------------------------------------------------------------------------------


def audit_every(value):
    """One merge in N is sampled. Unset: 5. Anything but 1 to 100: 1 (sample every merge)."""
    if value is None or str(value).strip() == "":
        return DEFAULT_AUDIT_EVERY
    text = str(value).strip()
    if text.isdigit() and 1 <= int(text) <= 100:
        return int(text)
    return 1


def sample_due(k, n):
    """The k-th autonomous merge of a class is sampled when k is a multiple of n."""
    return isinstance(k, int) and k > 0 and k % max(int(n), 1) == 0


def window_seconds(value):
    """`15m`, `2h`, `7d`. Unset or invalid: 7 days (a wider window demotes more, never less)."""
    match = re.match(r"^([1-9][0-9]{0,4})([mhd])$", str(value or "").strip())
    if not match:
        return DEFAULT_WINDOW
    return int(match[1]) * {"m": 60, "h": 3600, "d": 86400}[match[2]]


# --- promotion: rewrite exactly one grant ---------------------------------------------------------


def _check_inputs(grants, klass, tier, level, reason, by, at):
    if grants.errors:
        raise ValueError("the file has errors; fix them first: " + "; ".join(grants.errors))
    if klass not in TASK_CLASSES:
        raise ValueError(f"unknown class {klass!r}")
    if tier not in TIERS:
        raise ValueError(f"unknown tier {tier!r}")
    if level not in LADDER:
        raise ValueError(f"unknown level {level!r}")
    grant = grants.get(klass, tier)
    if not grant:
        raise ValueError(f"no grant for {klass}/{tier} in the file; add it by hand")
    if (
        not isinstance(reason, str)
        or len(reason.strip()) < MIN_REASON
        or any(c in reason for c in '"\\\n\r')
    ):
        raise ValueError(
            f"the reason must be one line of at least {MIN_REASON} characters, with no quotes"
        )
    if not LOGIN.fullmatch(str(by)):
        raise ValueError("approved_by must be one GitHub login")
    if not _valid_when(at):
        raise ValueError("approved_at must be YYYY-MM-DD or YYYY-MM-DDTHH:MMZ")
    return grant


def _rewrite(text, grant, klass, tier, level, reason, by, at):
    lines = text.split("\n")
    first, last = grant.span
    pad = " " * (len(lines[first - 1]) - len(lines[first - 1].lstrip(" ")))
    block = [
        f"{pad}level: {level}",
        f'{pad}reason: "{reason.strip()}"',
        f"{pad}approved_by: {by}",
        f'{pad}approved_at: "{at}"',
    ]
    new = "\n".join(lines[: first - 1] + block + lines[last:])
    check = loads(new).get(klass, tier)
    if not check or check.level != level:
        raise ValueError("the rewritten file did not read back")
    return new


def promote_text(text, klass, tier, level, reason, by, at):
    grant = _check_inputs(loads(text), klass, tier, level, reason, by, at)
    if rank(level) <= rank(grant.level):
        raise ValueError(f"{level} is not higher than {grant.level}: this is not a promotion")
    return _rewrite(text, grant, klass, tier, level, reason, by, at)


def grant_text(text, klass, tier, level, reason, by, at):
    """Write one grant at any valid level: lower, the same again, or higher.

    The same level again is how a person clears a demotion: the record names the grant by its
    approved_at, so a grant with a new date is a new grant. The same date is refused for that
    reason. A class that cannot be recognised from the change itself is refused `merge`, as the
    loader would cap it anyway.
    """
    grant = _check_inputs(loads(text), klass, tier, level, reason, by, at)
    if len(reason.strip()) > MAX_REASON or not GRANT_REASON.fullmatch(reason.strip()):
        raise ValueError(
            f"the reason must be at most {MAX_REASON} characters of letters, digits, spaces and "
            "basic punctuation (no quotes, backslash, backtick, $ or @)"
        )
    if klass not in RECOGNISED and rank(level) > rank("repair"):
        raise ValueError(
            f"{klass} cannot be recognised from the change itself, so it cannot be granted {level}"
        )
    if str(at) == str(grant.approved_at):
        raise ValueError(
            f"approved_at {at} is the date the grant already has; use a new date, so a demotion "
            "record for the old grant no longer names it"
        )
    return _rewrite(text, grant, klass, tier, level, reason, by, at)


# --- command line ---------------------------------------------------------------------------------


def _live(path):
    if not path:
        return None
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("check", "show", "level", "promote", "grant"):
        p = sub.add_parser(name)
        p.add_argument("--file", default=str(FILE))
        if name in ("show", "level"):
            p.add_argument("--live")
        if name in ("level", "promote", "grant"):
            p.add_argument("--class", dest="klass", required=True)
            p.add_argument("--tier", required=True)
        if name in ("promote", "grant"):
            p.add_argument("--level", required=True)
            p.add_argument("--reason", required=True)
            p.add_argument("--by", required=True)
            p.add_argument("--at", required=True)
    args = parser.parse_args(argv)
    if args.cmd in ("promote", "grant"):
        write = promote_text if args.cmd == "promote" else grant_text
        try:
            new = write(
                Path(args.file).read_text(),
                args.klass,
                args.tier,
                args.level,
                args.reason,
                args.by,
                args.at,
            )
        except (OSError, ValueError) as error:
            print(f"autonomy: {error}", file=sys.stderr)
            return 1
        Path(args.file).write_text(new)
        print(f"{args.klass}/{args.tier}: {args.level}, approved_by {args.by}, at {args.at}")
        return 0
    grants = load(args.file)
    if args.cmd == "check":
        for error in grants.errors:
            print(f"ERROR {error}")
        print(f"autonomy: {'ok' if not grants.errors else 'FAILED'} ({len(grants.all())} grants)")
        return 1 if grants.errors else 0
    live = _live(getattr(args, "live", None))
    if args.cmd == "level":
        level, notes = effective(grants, args.klass, args.tier, live)
        grant = grants.get(args.klass, args.tier)
        print(
            json.dumps(
                {
                    "class": args.klass,
                    "tier": args.tier,
                    "granted": granted(grants, args.klass, args.tier),
                    "effective": level,
                    "notes": notes,
                    "approved_at": grant.approved_at if grant else None,
                },
                indent=2,
            )
        )
        return 0
    row = "{:<18} {:<7} {:<8} {:<10} {:<12} {}"
    print(row.format("class", "tier", "granted", "effective", "approved_by", "approved_at"))
    for g in sorted(grants.all(), key=lambda g: (TASK_CLASSES.index(g.klass), TIERS.index(g.tier))):
        level, _ = effective(grants, g.klass, g.tier, live)
        print(row.format(g.klass, g.tier, g.level, level, g.approved_by, g.approved_at))
    for error in grants.errors:
        print(f"ERROR {error}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
