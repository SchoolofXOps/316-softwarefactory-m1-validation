#!/usr/bin/env python3
"""queue_stats.py: queue depth and pickup delay of the factory's pull requests, and the WIP check.

Queue depth: open pull requests whose branch starts with `factory/`.
Pickup delay: hours from the pull request being opened to the first review or comment by a person
who is not the author and not a bot. A pull request nobody has answered is "waiting", and its age
is reported separately, so a long wait is never hidden inside an average.

The work-in-progress check is the review queue's own limit: when the open factory pull requests
reach
the limit, the implementer does not start another build. Reviewers are the constraint; a factory
that keeps opening pull requests only lengthens the line.

Usage:
  queue_stats.py stats --repo OWNER/NAME [--now ISO] [--json]
  queue_stats.py wip   --repo OWNER/NAME [--limit N] [--github-output FILE]
      the limit is --limit, else $FACTORY_WIP_LIMIT, else 5; a value that is not a positive whole
      number is refused. Exit 0 under the limit, 1 at or over it, 2 on any error (fail closed).
Needs the `gh` command line tool. Standard library only.
"""

import argparse
import json
import os
import statistics
import subprocess
import sys
from datetime import UTC, datetime

DEFAULT_LIMIT = 5
FIELDS = "number,createdAt,isDraft,headRefName,author,reviews,comments,labels"


def parse_time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def is_bot(login):
    login = login or ""
    return login.endswith("[bot]") or login.startswith("app/") or login == "github-actions"


def factory_prs(prs):
    return [p for p in prs if str(p.get("headRefName", "")).startswith("factory/")]


def pickup_hours(pr):
    author = (pr.get("author") or {}).get("login")
    times = []
    for review in pr.get("reviews") or []:
        who = (review.get("author") or {}).get("login")
        if who and who != author and not is_bot(who) and review.get("submittedAt"):
            times.append(parse_time(review["submittedAt"]))
    for comment in pr.get("comments") or []:
        who = (comment.get("author") or {}).get("login")
        if who and who != author and not is_bot(who) and comment.get("createdAt"):
            times.append(parse_time(comment["createdAt"]))
    if not times:
        return None
    return (min(times) - parse_time(pr["createdAt"])).total_seconds() / 3600


def summarise(prs, now):
    now = parse_time(now)
    queue = factory_prs(prs)
    picked = [h for h in (pickup_hours(p) for p in queue) if h is not None]
    waiting = [
        (now - parse_time(p["createdAt"])).total_seconds() / 3600
        for p in queue
        if pickup_hours(p) is None
    ]
    return {
        "queue_depth": len(queue),
        "drafts": sum(1 for p in queue if p.get("isDraft")),
        "waiting": len(waiting),
        "oldest_waiting_hours": max(waiting) if waiting else None,
        "pickup_hours": {
            "count": len(picked),
            "median": statistics.median(picked) if picked else None,
            "max": max(picked) if picked else None,
        },
        "pull_requests": [p["number"] for p in queue],
    }


def parse_limit(value):
    if value is None or str(value).strip() == "":
        return DEFAULT_LIMIT
    text = str(value).strip()
    if not text.isdigit() or int(text) < 1:
        raise ValueError(
            f"the work-in-progress limit must be a positive whole number, not {text!r}"
        )
    return int(text)


def wip_decision(prs, limit):
    depth = len(factory_prs(prs))
    return {"open": depth, "limit": limit, "blocked": depth >= limit}


def fetch(repo):
    done = subprocess.run(
        ["gh", "pr", "list", "--repo", repo, "--state", "open", "--limit", "200", "--json", FIELDS],
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        raise RuntimeError(done.stderr.strip() or "gh pr list failed")
    return json.loads(done.stdout)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("stats")
    s.add_argument("--repo", required=True)
    s.add_argument("--now")
    s.add_argument("--json", action="store_true")
    w = sub.add_parser("wip")
    w.add_argument("--repo", required=True)
    w.add_argument("--limit")
    w.add_argument("--github-output")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "wip":
            limit = parse_limit(
                args.limit if args.limit is not None else os.environ.get("FACTORY_WIP_LIMIT")
            )
            decision = wip_decision(fetch(args.repo), limit)
            if args.github_output:
                with open(args.github_output, "a") as handle:
                    handle.write(f"blocked={'true' if decision['blocked'] else 'false'}\n")
                    handle.write(f"open={decision['open']}\nlimit={decision['limit']}\n")
            print(json.dumps(decision))
            return 1 if decision["blocked"] else 0
        now = args.now or datetime.now(UTC).isoformat()
        stats = summarise(fetch(args.repo), now)
        if args.json:
            print(json.dumps(stats, indent=2))
        else:
            print(f"queue depth: {stats['queue_depth']} ({stats['drafts']} drafts)")
            print(f"waiting for a first human response: {stats['waiting']}")
            if stats["oldest_waiting_hours"] is not None:
                print(f"oldest waiting: {stats['oldest_waiting_hours']:.1f} h")
            p = stats["pickup_hours"]
            if p["count"]:
                print(
                    f"pickup delay over {p['count']}: median {p['median']:.1f} h, max {p['max']:.1f} h"  # noqa: E501
                )
            else:
                print("pickup delay: no pull request has had a human response yet")
        return 0
    except (ValueError, RuntimeError, OSError) as error:
        print(f"queue_stats: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
