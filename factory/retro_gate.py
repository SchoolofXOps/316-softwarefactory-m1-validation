#!/usr/bin/env python3
"""retro_gate.py: when the retro workflow (retro.yml) runs, and what it reads.

A retro reads merged work and proposes one small change to AGENTS.md, as a pull request for a
person. It is throttled: it runs when N pull requests have been merged since the last retro
(the later of: its last proposal, its last run whose agent step ran; a retro that proposed
nothing still read those merges). Real value 10, the repository variable FACTORY_RETRO_EVERY;
the lab sets 1, every merge. It never runs for a maintenance pull request (a retro, a ratchet,
anything marked `factory:no-chain`, a branch named factory/retro-* or factory/ratchet-*, or a
delivery's deliver/* image bump), and those do not count towards N either: merging the retro's
own proposal must not start the next retro. While a retro proposal is open, no new one starts.

The agent's reply is read by `proposal`: {"changed": bool, "rationale": str, "evidence": [str]}.
Text is cut and defused; anything else is unusable. `pr-body` writes the pull request's
description from fixed words around it.

Usage:
  retro_gate.py proposal --reply FILE --out FILE
  retro_gate.py pr-body  --proposal FILE --read 3,4 --run-url URL
  retro_gate.py decide --pr-json FILE --merged-json FILE [--last-retro-at ISO ...]
                       [--open-retros N] [--every N]
      --pr-json      the pull request this push merged (`null` when the push merged none)
      --merged-json  recently merged pull requests, as the API lists them
Prints {"go": bool, "reason": str, "since": [numbers], "read": [numbers]}: `read` is what the
retro reads, the pull request that started it and the newest others, N in all.
Exit 0, 2 on a usage error.
Standard library only.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from explore_result import _clean, _object  # noqa: E402

REAL_EVERY = 10
MAX_TEXT = 1500
MAX_EVIDENCE = 6
MAINTENANCE_LABELS = {"factory:retro", "factory:ratchet", "factory:no-chain"}
# deliver/ branches are the delivery workflow's image bumps (Module 10): automated, no lessons.
MAINTENANCE_BRANCHES = ("factory/retro-", "factory/ratchet-", "deliver/")


def _labels(pr):
    return {x.get("name") if isinstance(x, dict) else x for x in pr.get("labels") or []}


def is_maintenance(pr):
    branch = str((pr.get("head") or {}).get("ref") or pr.get("headRefName") or "")
    return bool(_labels(pr) & MAINTENANCE_LABELS) or branch.startswith(MAINTENANCE_BRANCHES)


def decide(pr, merged, last_retro_at, open_retros, every):
    # One time or several (the last proposal, the last run whose agent ran): the latest counts.
    # A retro that proposed nothing opens no pull request, but it did read those merges.
    if isinstance(last_retro_at, (list, tuple)):
        last_retro_at = max((t for t in last_retro_at if t), default=None)
    if not pr:
        return {"go": False, "reason": "this push merged no pull request", "since": []}
    if is_maintenance(pr):
        why = f"#{pr.get('number')} is a maintenance pull request: it starts no retro"
        return {"go": False, "since": [], "reason": why}
    if open_retros:
        return {"go": False, "since": [],
                "reason": "a retro proposal is still open: a person reviews it first"}  # fmt: skip
    since = sorted(
        {
            p["number"]
            for p in [*merged, pr]
            if p.get("merged_at")
            and not is_maintenance(p)
            and (not last_retro_at or p["merged_at"] > last_retro_at)
        }
    )
    if len(since) < every:
        why = f"{len(since)} of {every} merged pull requests since the last retro"
        return {"go": False, "since": since, "reason": why}
    this = pr.get("number")
    others = [n for n in since if n != this]
    read = sorted(([this] if this else []) + (others[-(every - 1) :] if every > 1 else []))
    why = f"{len(since)} merged pull requests since the last retro (every {every})"
    return {"go": True, "since": since, "read": read, "reason": why}


def proposal(reply):
    data = _object(reply)
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("changed"), bool)
        or not isinstance(data.get("rationale"), str)
        or not data["rationale"].strip()
    ):
        return {"usable": False, "changed": False, "rationale": "", "evidence": []}
    evidence = data.get("evidence") if isinstance(data.get("evidence"), list) else []
    return {
        "usable": True,
        "changed": data["changed"],
        "rationale": _clean(data["rationale"], MAX_TEXT),
        "evidence": [_clean(e, 300) for e in evidence if isinstance(e, str) and e.strip()][
            :MAX_EVIDENCE
        ],
    }


def pr_body(result, read, run_url):
    lines = [
        "A retro read the merged work below and proposes this change to `AGENTS.md`, the "
        "instructions every factory run starts from.",
        "",
        "Read: " + ", ".join(f"#{n}" for n in read),
        "",
        "**Why**",
        "",
        result["rationale"],
        "",
    ]
    if result["evidence"]:
        lines += ["**Evidence**", ""] + [f"- {e}" for e in result["evidence"]] + [""]
    lines += [
        "**What happens next**",
        "",
        "This changes the factory's own instructions, so a person reviews it and decides. The "
        "merge policy asks a code owner to approve it whatever its risk tier, and the factory "
        "never "
        "merges it. Nothing reviews or reworks it automatically, and merging it starts no retro.",
        "",
        f"Run: {run_url}",
    ]
    return "\n".join(lines) + "\n"


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("decide")
    d.add_argument("--pr-json", required=True)
    d.add_argument("--merged-json", required=True)
    d.add_argument("--last-retro-at", action="append", default=[])
    d.add_argument("--open-retros", type=int, default=0)
    d.add_argument("--every", type=int, default=REAL_EVERY)
    p = sub.add_parser("proposal")
    p.add_argument("--reply", required=True)
    p.add_argument("--out", required=True)
    b = sub.add_parser("pr-body")
    b.add_argument("--proposal", required=True)
    b.add_argument("--read", default="")
    b.add_argument("--run-url", default="")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.cmd == "proposal":
        path = Path(args.reply)
        result = proposal(path.read_text(errors="replace") if path.is_file() else "")
        Path(args.out).write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps({"usable": result["usable"], "changed": result["changed"]}))
        return 0
    if args.cmd == "pr-body":
        result = json.loads(Path(args.proposal).read_text())
        read = [int(x) for x in args.read.split(",") if x.strip().isdigit()]
        print(pr_body(result, read, args.run_url), end="")
        return 0
    if args.every < 1:
        print("retro_gate: --every must be 1 or more", file=sys.stderr)
        return 2
    try:
        pr = json.loads(Path(args.pr_json).read_text().strip() or "null")
        merged = json.loads(Path(args.merged_json).read_text().strip() or "[]")
    except (OSError, ValueError) as error:
        print(f"retro_gate: {error}", file=sys.stderr)
        return 2
    result = decide(pr, merged if isinstance(merged, list) else [], args.last_retro_at,
                    args.open_retros, args.every)  # fmt: skip
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
