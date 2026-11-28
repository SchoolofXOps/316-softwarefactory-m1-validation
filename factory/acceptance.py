#!/usr/bin/env python3
"""acceptance.py: the named acceptance checks a ticket may ask for, and nothing else.

A ticket says "done means this check passes". The check is chosen by NAME, with a label on the
issue (`check:known-bug`), and the name must be a key of ALLOWLIST below. The command that runs is
the one written here, in this file, reviewed like any other code. Text from the issue is never
executed: not the ticket body, not a form field, not a label's description.

Why a label and not a field in the ticket form: anyone who can open an issue can write the form;
only people with triage access or above can apply a label, and the run reads the labels the
person had put on the ticket when they applied `factory:build`.

To add a check: add an entry to ALLOWLIST (every command starts with `uv run`), add a test, and
get the change reviewed. That is the whole interface.

Usage:
  uv run python factory/acceptance.py select --labels-json '["check:known-bug"]'
      prints {"name", "error"}; exit 1 on error
  uv run python factory/acceptance.py commands NAME
      prints the commands as a JSON list of argv lists; exit 2 if the name is unknown
  uv run python factory/acceptance.py builtin NAME [--repo DIR]
      runs one of the checks written in this file
Standard library only.
"""

import argparse
import json
import re
import sys
from pathlib import Path

PREFIX = "check:"

REPRODUCE = ["uv", "run", "python", "scripts/reproduce_last_seat.py"]

ALLOWLIST = {
    # The last-seat ticket: the known-bug test passes, and the reproduce script against a real
    # server exits 0 three times in a row (one run can pass by luck).
    "known-bug": [
        ["uv", "run", "pytest", "tests/known_bugs", "-q"],
        REPRODUCE,
        REPRODUCE,
        REPRODUCE,
    ],
    # A schema ticket that asks for the column to be in the initial migration. Defined below.
    "initial-migration-note": [
        ["uv", "run", "python", "factory/acceptance.py", "builtin", "initial-migration-note"],
    ],
}


def select(labels):
    names = []
    for label in labels:
        if label.startswith(PREFIX):
            names.append(label[len(PREFIX) :])
    if not names:
        return {"name": None, "error": None}
    if len(names) > 1:
        return {"name": None, "error": "A ticket may name one acceptance check; it names several."}
    name = names[0]
    if name not in ALLOWLIST:
        known = ", ".join(sorted(ALLOWLIST))
        return {
            "name": None,
            "error": f"'{name}' is not one of the named checks ({known}).",
        }
    return {"name": name, "error": None}


def commands(name):
    return [list(argv) for argv in ALLOWLIST[name]]


def check_initial_migration_note(repo):
    """The initial migration must define a `note` column on audit_log."""
    path = Path(repo) / "migrations" / "0001_initial.sql"
    try:
        sql = path.read_text()
    except OSError:
        return False, "migrations/0001_initial.sql cannot be read."
    match = re.search(
        r"CREATE TABLE\s+(?:IF NOT EXISTS\s+)?audit_log\s*\((.*?)\)\s*;", sql, re.I | re.S
    )
    if match and re.search(r"^\s*note\s+TEXT\b", match.group(1), re.I | re.M):
        return True, "migrations/0001_initial.sql defines audit_log.note."
    return False, (
        "migrations/0001_initial.sql does not define a note column on audit_log. "
        "The acceptance check reads that file; a later migration does not count."
    )


BUILTINS = {"initial-migration-note": check_initial_migration_note}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_select = sub.add_parser("select")
    p_select.add_argument("--labels-json", required=True)
    p_commands = sub.add_parser("commands")
    p_commands.add_argument("name")
    p_builtin = sub.add_parser("builtin")
    p_builtin.add_argument("name")
    p_builtin.add_argument("--repo", default=".")
    args = parser.parse_args(argv)

    if args.cmd == "select":
        try:
            labels = json.loads(args.labels_json)
            if not isinstance(labels, list):
                raise ValueError
        except ValueError:
            print("acceptance: --labels-json must be a JSON list", file=sys.stderr)
            return 2
        result = select(labels)
        print(json.dumps(result))
        return 1 if result["error"] else 0
    if args.cmd == "commands":
        if args.name not in ALLOWLIST:
            print(f"acceptance: unknown check '{args.name}'", file=sys.stderr)
            return 2
        print(json.dumps(commands(args.name)))
        return 0
    if args.name not in BUILTINS:
        print(f"acceptance: no built-in check '{args.name}'", file=sys.stderr)
        return 2
    ok, message = BUILTINS[args.name](args.repo)
    print(message)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
