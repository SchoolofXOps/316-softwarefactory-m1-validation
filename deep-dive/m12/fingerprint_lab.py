#!/usr/bin/env python3
"""fingerprint_lab.py: how many tickets would each fingerprint file for the same events?

A fingerprint decides what counts as "the same problem". Too narrow, and one incident files a
ticket per workshop, per status code or per minute. Too broad, and two different problems share
one ticket and the second is never seen. This replays a log (and optionally a feedback list)
through three keys each and counts the distinct fingerprints, which is the number of tickets the
monitor would keep open.

  monitor   narrow  rule + the path with its workshop id + the exact status
            chosen  rule + the route template + the status class  (factory/ticket_source.py)
            broad   the status class only
  feedback  exact       page + the text as typed
            normalised  page + lower case, punctuation and extra space removed  (ticket_source.py)
            page_only   the page alone

Usage: fingerprint_lab.py --log FILE [--feedback-json FILE]
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "factory"))
import ticket_source  # noqa: E402


def monitor_keys(lines):
    records = [
        r for r in ticket_source.parse_lines(lines) if ticket_source._matches("booking-5xx", r)
    ]
    keys = {
        "narrow": {(r["path"], r["status"]) for r in records},
        "chosen": {ticket_source.monitor_fingerprint("booking-5xx") for _ in records},
        "broad": {str(r["status"])[0] + "xx" for r in records},
    }
    return {name: len(values) for name, values in keys.items()}


def feedback_keys(rows):
    keys = {
        "exact": {(r["page"], r["text"]) for r in rows},
        "normalised": {ticket_source.feedback_fingerprint(r["page"], r["text"]) for r in rows},
        "page_only": {r["page"] for r in rows},
    }
    return {name: len(values) for name, values in keys.items()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--log", required=True)
    parser.add_argument("--feedback-json")
    args = parser.parse_args(argv)
    with open(args.log, encoding="utf-8", errors="replace") as handle:
        counts = monitor_keys(handle)
    print("monitor (booking-5xx): tickets each key would keep open")
    for name, n in counts.items():
        print(f"  {name:<10} {n}")
    if args.feedback_json:
        rows = json.loads(Path(args.feedback_json).read_text())
        print("feedback: tickets each key would keep open")
        for name, n in feedback_keys(rows).items():
            print(f"  {name:<10} {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
