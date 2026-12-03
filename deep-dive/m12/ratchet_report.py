#!/usr/bin/env python3
"""ratchet_report.py: what is left on the exception list, how big each step is, and who may take it.

For every name on factory/strict-exceptions.txt: the number of errors `mypy --strict` reports for
that file alone, its length, and whether the ratchet may take it (a policy file such as
app/logs.py is left for a person). Then the proof that the list can only shrink even before a
person reads a change: a name added on one side only exempts nothing.

Usage: ratchet_report.py [--root DIR] [--json]
"""

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "factory"))
import protected_paths  # noqa: E402
import typecheck  # noqa: E402


def strict_errors(root, name):
    done = subprocess.run(
        [sys.executable, "-I", "-m", "mypy", *typecheck.MYPY_FLAGS,
         "--config-file", str(typecheck.TRUSTED_ROOT / "pyproject.toml"), name],
        cwd=root, capture_output=True, text=True, check=False,
    )  # fmt: skip
    return sum(1 for line in done.stdout.splitlines() if ": error:" in line)


def report(root):
    root = Path(root)
    names = typecheck.read_list(root / typecheck.LIST_NAME)
    rows = []
    for name in names:
        path = root / name
        rows.append(
            {
                "file": name,
                "strict_errors": strict_errors(root, name),
                "lines": len(path.read_text().splitlines()) if path.is_file() else 0,
                "who": "a person" if protected_paths.is_protected(name) else "ratchet",
            }
        )
    return {"files": rows, "next": typecheck.next_file(names)}


def added_name_is_inert(root, name, tmp):
    """Add `name` to a copy of the list (the candidate's side) and see what the check does."""
    base = Path(root) / typecheck.LIST_NAME
    head = Path(tmp) / "head.txt"
    head.write_text(base.read_text() + name + "\n")
    lists = [base, head]
    sets = [set(typecheck.read_list(p)) for p in lists]
    return {
        "exempt_with_both_lists": name in set.intersection(*sets),
        "shrink_only_ok": typecheck.shrink_only(base, head)["ok"],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    result = report(args.root)
    with tempfile.TemporaryDirectory() as tmp:
        result["added_name"] = added_name_is_inert(args.root, "app/server.py", tmp)
    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    print(f"{'file':<22} {'strict errors':>13} {'lines':>6}  who")
    for row in result["files"]:
        print(f"{row['file']:<22} {row['strict_errors']:>13} {row['lines']:>6}  {row['who']}")
    print(f"next for the ratchet: {result['next']}")
    added = result["added_name"]
    print(
        "a name added on one side: exempt="
        f"{str(added['exempt_with_both_lists']).lower()}, shrink-only ok="
        f"{str(added['shrink_only_ok']).lower()}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
