#!/usr/bin/env python3
"""counter_metrics.py: read two scorecards and say where a headline improved while its counter got
worse.

Each headline number can be pushed up by doing something that hurts another number. The pairs:

  gate first-pass yield up       <-> reverts within 7 days up   (easier gates, worse changes)
  lead time, ticket to merge down <-> review wait for factory PRs down to almost nothing
                                     (merging without reading) and reverts up
  usage per merged PR down       <-> gate first-pass yield down (cheaper runs that fail more)
  rework rounds down             <-> reverts within 30 days up  (less pushback, more breakage)

Input: two JSON files written by `factory/scorecard.py report --json`.
Usage: counter_metrics.py --before A.json --after B.json
Exit:  0 nothing suspicious, 1 at least one headline improved while its counter worsened.
Standard library only.
"""

import argparse
import json
import sys
from pathlib import Path


def pick(card, path):
    value = card
    for key in path.split("."):
        value = value.get(key) if isinstance(value, dict) else None
    return value


# (headline, better when, counter, worse when)
PAIRS = [
    ("gate_first_pass_yield.value", "up", "reverts.within_7_days.value", "up"),
    ("lead_time_hours.ticket_to_merge.median", "down", "reverts.within_7_days.value", "up"),
    ("lead_time_hours.ticket_to_merge.median", "down", "review_wait_hours.factory.median", "down"),
    ("usage_per_merged_pr.turns", "down", "gate_first_pass_yield.value", "down"),
    ("rework_rounds.total", "down", "reverts.within_30_days.value", "up"),
]


def moved(before, after, direction):
    if before is None or after is None or before == after:
        return False
    return after > before if direction == "up" else after < before


def check(before, after):
    findings = []
    for headline, good, counter, bad in PAIRS:
        h = (pick(before, headline), pick(after, headline))
        c = (pick(before, counter), pick(after, counter))
        if moved(*h, good) and moved(*c, bad):
            findings.append(
                {
                    "headline": headline,
                    "from": h[0],
                    "to": h[1],
                    "counter": counter,
                    "counter_from": c[0],
                    "counter_to": c[1],
                }
            )
    return findings


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--before", required=True)
    parser.add_argument("--after", required=True)
    args = parser.parse_args(argv)
    before = json.loads(Path(args.before).read_text())
    after = json.loads(Path(args.after).read_text())
    findings = check(before, after)
    for f in findings:
        print(
            f"{f['headline']} improved ({f['from']} -> {f['to']}) while {f['counter']} "
            f"got worse ({f['counter_from']} -> {f['counter_to']})"
        )
    print(f"counter_metrics: {len(findings)} headline(s) to question")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
