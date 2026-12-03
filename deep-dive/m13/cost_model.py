#!/usr/bin/env python3
"""cost_model.py: the cost of an error against the cost of checking, from real run records.

Per change, in person-minutes:
  review every change             review_minutes
  autonomy with 1-in-N sampling   review_minutes / N  +  bad_rate * error_minutes
  break-even bad rate             review_minutes * (1 - 1/N) / error_minutes

From the run records come: how many changes the factory merged on its own, how many were
reverted, the minutes the machine spent checking each one, and the minutes from an autonomous
merge to its revert. Two numbers are yours, because no run can measure them: how long a person
takes to review one such change, and what one bad change costs you (the minutes of an incident,
times the people in it). A bad rate from a handful of runs is not a rate: the tool says how many
runs it is from.

Usage: cost_model.py --runs FILE --review-minutes M --error-minutes M [--every 5]
"""

import argparse
import json
import sys
from pathlib import Path


def from_runs(runs):
    merges = runs.get("autonomous_merges") or []
    reverted = [m for m in merges if m.get("reverted_after_minutes") is not None]
    checks = [m["check_minutes"] for m in merges if m.get("check_minutes") is not None]
    return {
        "merges": len(merges),
        "reverted": len(reverted),
        "bad_rate": len(reverted) / len(merges) if merges else 0.0,
        "check_minutes": sum(checks) / len(checks) if checks else 0.0,
        "minutes_to_revert": (sum(m["reverted_after_minutes"] for m in reverted) / len(reverted)
                              if reverted else None),  # fmt: skip
    }


def compare(bad_rate, review_minutes, error_minutes, every):
    return {
        "review_per_change": review_minutes,
        "autonomy_per_change": review_minutes / every + bad_rate * error_minutes,
        "break_even_bad_rate": review_minutes * (1 - 1 / every) / error_minutes,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs", required=True)
    parser.add_argument("--review-minutes", type=float, required=True)
    parser.add_argument("--error-minutes", type=float, required=True)
    parser.add_argument("--every", type=int, default=5)
    parser.add_argument("--bad-rate", type=float, help="use this instead of the runs' own rate")
    args = parser.parse_args(argv)
    facts = from_runs(json.loads(Path(args.runs).read_text()))
    rate = facts["bad_rate"] if args.bad_rate is None else args.bad_rate
    result = compare(rate, args.review_minutes, args.error_minutes, args.every)
    print(f"bad rate in these runs: {facts['reverted']} of {facts['merges']} "
          f"(too few runs to be a rate; pass --bad-rate to try your own)")  # fmt: skip
    minutes = facts["check_minutes"]
    print(f"machine check per change: {minutes:.1f} minutes of gates, not a person's")
    if facts["minutes_to_revert"] is not None:
        print(f"merge to revert: {facts['minutes_to_revert']:.1f} minutes")
    print(f"bad rate used: {rate:.1%}, review {args.review_minutes:g} min, "
          f"one bad change {args.error_minutes:g} min, audit 1 in {args.every}")  # fmt: skip
    print(f"person-minutes per change, review every change: {result['review_per_change']:.1f}")
    print(f"person-minutes per change, autonomy + audit:     {result['autonomy_per_change']:.1f}")
    print(f"break-even bad rate: {result['break_even_bad_rate']:.1%} "
          "(below it, autonomy costs less)")  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
