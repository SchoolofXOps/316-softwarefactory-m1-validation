#!/usr/bin/env python3
"""floor_lab.py: the demotion floor, scenario by scenario, through the factory's own code.

Each row is one state of factory/autonomy.yaml plus the live facts the merge policy would read
(provenance, code owners, demotion records), and the level factory/autonomy.py gives the
dependency-update class at tier low. Nothing here talks to GitHub.

Usage: floor_lab.py [--json]
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "factory"))
import autonomy  # noqa: E402

FIRST, SECOND = "2026-12-03T10:15Z", "2026-12-10T09:00Z"


def grant(level="merge", at=FIRST, by="alice", klass="dependency-update"):
    return autonomy.loads(
        f'version: 1\nclasses:\n  {klass}:\n    low:\n      level: {level}\n'
        f'      reason: "Lock-file bumps of packages we already use."\n'
        f'      approved_by: {by}\n      approved_at: "{at}"\n'
    )


RECORD = {"class": "dependency-update", "tier": "low", "from": "merge", "to": "repair",
          "grant": FIRST, "pr": 41}  # fmt: skip
OK = {"provenance_ok": True, "owners": ["alice"], "demotions": []}


def scenarios():
    cases = [
        ("promoted, approved by a code owner", grant(), OK, "dependency-update"),
        ("the same grant after a revert inside the window", grant(),
         {**OK, "demotions": [RECORD]}, "dependency-update"),
        ("a later status tries to clear the record", grant(),
         {**OK, "demotions": [RECORD, {"unreadable": "cleared"}]}, "dependency-update"),
        ("the bot edits autonomy.yaml without a reviewed pull request", grant(at=SECOND),
         {**OK, "provenance_ok": False, "demotions": [RECORD]}, "dependency-update"),
        ("a reviewed pull request writes a new grant", grant(at=SECOND),
         {**OK, "demotions": [RECORD]}, "dependency-update"),
        ("a promotion that names someone who is not a code owner", grant(by="mallory"), OK,
         "dependency-update"),
        ("docs promoted to merge (not recognised from the change)", grant(klass="docs"), OK,
         "docs"),
    ]  # fmt: skip
    rows = []
    for name, grants, live, klass in cases:
        level, notes = autonomy.effective(grants, klass, "low", live)
        rows.append({"scenario": name, "granted": autonomy.granted(grants, klass, "low"),
                     "records": len(live["demotions"]), "effective": level,
                     "why": notes[-1] if notes else ""})  # fmt: skip
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    rows = scenarios()
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    print(f"{'scenario':<62} {'granted':<8} {'records':>7}  effective")
    for r in rows:
        print(f"{r['scenario']:<62} {r['granted']:<8} {r['records']:>7}  {r['effective']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
