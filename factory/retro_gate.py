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
Text is cut and neutralised; anything else is unusable. The proposal's own words go to the run's
artifact (scanned), never to the pull request: `pr-body` writes the description from fixed words
and the numbers of the pull requests that were read. The text the agent ADDED to AGENTS.md is
the one piece of agent text that is published, so `diff-check` refuses a diff that holds a link,
an image, an @mention or a long encoded run, and the pull request is a draft for a person.
It cannot catch a short payload written as ordinary prose (see the lab README, "Limits").

Usage:
  retro_gate.py proposal --reply FILE --out FILE
  retro_gate.py pr-body  --read 3,4 --run-url URL
  retro_gate.py pr-file  --pr-json FILE --out FILE [--repo OWNER/REPO]
                                          what the agent reads about one merged PR (--repo: also
                                          keep authors with write access there)
  retro_gate.py diff-check --patch FILE                 exit 1 if the added text is refused
  retro_gate.py own-pulls --pulls-json FILE --repo OWNER/REPO --prefix factory/retro-
  retro_gate.py last-agent --jobs-ndjson FILE           when an earlier run's agent step started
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
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import untrusted  # noqa: E402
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
    """The pull request's description: fixed words and the numbers that were read. `result` (the
    agent's proposal) is accepted and not used: none of its sentences are published here."""
    lines = [
        "A retro read the merged work below and proposes this change to `AGENTS.md`, the "
        "instructions every factory run starts from. This is a draft.",
        "",
        "Read: " + ", ".join(f"#{n}" for n in read),
        "",
        "**What to read**",
        "",
        "The change is the diff of this pull request. The retro's own reasoning is in this run's "
        "`retro-run` artifact (`proposal.json`, kept 7 days). It is text a model wrote after "
        "reading other people's comments: treat it as untrusted. It is not copied here.",
        "",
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


# --- the text the agent added ---------------------------------------------------------------------

_MENTION = re.compile(r"@\w")
_LINK = re.compile(r"(?i)\b(?:https?|ftp|data|javascript):|\bwww\.|//[a-z0-9-]+\.[a-z]{2,}")
_IMAGE = re.compile(r"(?i)!\s*\[|<\s*img\b")
# A run of base64, base64url or hex characters. Words, paths and kebab-case names break it at `/`
# and `.`; what is left is judged on its mix of letters and digits.
_RUN = re.compile(r"[A-Za-z0-9+=_-]{20,}")
_HEX = re.compile(r"[0-9a-fA-F]{20,}")
PROBLEMS = {
    "mention": "an @mention",
    "link": "a link",
    "image": "an image",
    "encoded": "a long run that looks encoded (base64 or hex)",
}


def _encoded(line):
    if _HEX.search(line):
        return True
    for run in _RUN.findall(line):
        digits = sum(c.isdigit() for c in run)
        letters = sum(c.isalpha() for c in run)
        if digits >= 2 and letters >= 2:
            return True
    return False


def diff_problems(patch):
    """The kinds of text the lines a patch ADDS must not hold. Returns codes from PROBLEMS, never
    the text itself. Context and removed lines are not judged: they were there before."""
    found = set()
    for line in str(patch).splitlines():
        if not line.startswith("+") or line.startswith("+++"):
            continue
        text = line[1:]
        if _MENTION.search(text):
            found.add("mention")
        if _LINK.search(text):
            found.add("link")
        if _IMAGE.search(text):
            found.add("image")
        if _encoded(text):
            found.add("encoded")
    return sorted(found)


# --- which pull requests are the retro's own, and when its agent last ran -------------------------

BOT = "github-actions[bot]"


def own_pulls(pulls, repo, prefix):
    """{"open": n, "last": iso} for the pull requests on a `prefix` branch that this repository's
    bot opened. A pull request from a fork reports the fork's branch name, and anyone can pick
    one, so it counts for nothing: only the head repository and the author decide."""
    open_count, last = 0, ""
    for pull in pulls if isinstance(pulls, list) else []:
        head = pull.get("head") or {}
        owner = (head.get("repo") or {}).get("full_name")
        if (
            not str(head.get("ref") or "").startswith(prefix)
            or not repo
            or owner != repo
            or (pull.get("user") or {}).get("login") != BOT
        ):
            continue
        if pull.get("state") == "open":
            open_count += 1
        last = max(last, str(pull.get("created_at") or ""))
    return {"open": open_count, "last": last}


def last_agent_start(jobs):
    """When the `Agent` step of a `build` job started, in one run's job list ("" if it never
    did). The result of the job does not matter: a build that timed out after the agent started
    used the model, so the count of merged pull requests starts again after it."""
    started = ""
    for job in jobs if isinstance(jobs, list) else []:
        if not isinstance(job, dict) or job.get("name") != "build":
            continue
        for step in job.get("steps") or []:
            if (
                isinstance(step, dict)
                and step.get("name") == "Agent"
                and step.get("started_at")
                and step.get("conclusion") != "skipped"
            ):
                started = max(started, str(step["started_at"]))
    return started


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
    b.add_argument("--read", default="")
    b.add_argument("--run-url", default="")
    f = sub.add_parser("pr-file")
    f.add_argument("--pr-json", required=True)
    f.add_argument("--out", required=True)
    f.add_argument("--repo", default="", help="also keep authors with write access here")
    c = sub.add_parser("diff-check")
    c.add_argument("--patch", required=True)
    o = sub.add_parser("own-pulls")
    o.add_argument("--pulls-json", required=True)
    o.add_argument("--repo", required=True)
    o.add_argument("--prefix", required=True)
    la = sub.add_parser("last-agent")
    la.add_argument("--jobs-ndjson", required=True)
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
        read = [int(x) for x in args.read.split(",") if x.strip().isdigit()]
        print(pr_body(None, read, args.run_url), end="")
        return 0
    if args.cmd == "pr-file":
        try:
            pr = json.loads(Path(args.pr_json).read_text())
        except (OSError, ValueError) as error:
            print(f"retro_gate: {error}", file=sys.stderr)
            return 2
        Path(args.out).write_text(untrusted.pr_markdown(pr, args.repo or None))
        return 0
    if args.cmd == "diff-check":
        try:
            found = diff_problems(Path(args.patch).read_text(errors="replace"))
        except OSError as error:
            print(f"retro_gate: {error}", file=sys.stderr)
            return 2
        for code in found:
            print(f"refused: the text the agent added holds {PROBLEMS[code]} ({code})")
        print("text check: " + ("refused" if found else "ok"))
        return 1 if found else 0
    if args.cmd == "own-pulls":
        try:
            pulls = json.loads(Path(args.pulls_json).read_text().strip() or "[]")
        except (OSError, ValueError) as error:
            print(f"retro_gate: {error}", file=sys.stderr)
            return 2
        print(json.dumps(own_pulls(pulls, args.repo, args.prefix)))
        return 0
    if args.cmd == "last-agent":
        try:
            lines = Path(args.jobs_ndjson).read_text().splitlines()
            print(max((last_agent_start(json.loads(x)) for x in lines if x.strip()), default=""))
        except (OSError, ValueError) as error:
            print(f"retro_gate: {error}", file=sys.stderr)
            return 2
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
