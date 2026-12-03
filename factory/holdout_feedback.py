#!/usr/bin/env python3
"""holdout_feedback.py: the words that go back to the ticket after a holdout failure.

Every time somebody learns which hidden scenario failed, the holdout is a little less hidden: a
person pastes the message into the ticket, the ticket is read by the next run, and the next patch
is written to pass what it was told. So the feedback names the BEHAVIOUR CATEGORY that failed
(concurrency, notification, ...) and nothing finer: no scenario name, no request, no assertion
message, no count. The details stay in a file inside the evaluate job that is never uploaded.

Usage:  uv run python factory/holdout_feedback.py --holdout holdout.json [--why TEXT]
Prints the text. Exit 0. Standard library only.
"""

import argparse
import json
import re
import sys
from pathlib import Path

PRIVATE = (
    "The scenarios themselves are not shown: they are kept where the agent cannot read them. "
    "A person with access to the evaluator repository can run them against this change and read "
    "what failed."
)


def compose(holdout, mismatch=""):
    if not holdout or not isinstance(holdout, dict) or "verdict" not in holdout:
        return (
            "The holdout step produced no result for this change, so it could not be judged.\n\n"
            + PRIVATE
        )
    lines = []
    idle = re.search(
        r"expected category ([a-z0-9_-]{1,40}) has "
        r"(?:no scenario that passed|scenarios that did not run)",
        mismatch,
    )
    if idle:
        lines.append(
            f"The hidden scenarios of the category {idle.group(1)} did not all run to a pass on "
            "this change, so that behaviour was not checked."
        )
        mismatch = ""
    if "expected category" in mismatch:
        mismatch = ""
    if mismatch:
        lines.append(f"The result could not be tied to this change: {mismatch}.")
    candidate = holdout.get("candidate") or {}
    if candidate.get("tree_unchanged_during_run") is False:
        lines.append("The candidate changed its own files while the scenarios ran.")
    bad = [
        name
        for name, counts in sorted((holdout.get("categories") or {}).items())
        if counts.get("failed") or counts.get("errored")
    ]
    if bad:
        lines.append("Behaviour that did not hold, by category: " + ", ".join(bad) + ".")
    if not lines:
        lines.append("The holdout scenarios did not all pass.")
    return "\n".join(lines) + "\n\n" + PRIVATE


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--holdout", required=True)
    parser.add_argument("--why", default="")
    args = parser.parse_args(argv)
    try:
        holdout = json.loads(Path(args.holdout).read_text())
    except (OSError, ValueError):
        holdout = None
    known = ("different tree", "bound", "expected category")
    why = args.why if any(word in args.why for word in known) else ""
    print(compose(holdout, why))
    return 0


if __name__ == "__main__":
    sys.exit(main())
