#!/usr/bin/env python3
"""codeowners.py: who owns a path, by the rules GitHub documents for CODEOWNERS.

Documented (docs.github.com, "About code owners"): the last matching pattern takes the most
precedence; `!` negation and `[ ]` ranges do not work; lines with invalid syntax are skipped.
This reads the subset the lab uses: `*`, `*.ext`, `/dir/`, `dir/`, `/file`, `**`.

A team owner (`@org/team`) cannot be resolved here, so an approval is never counted for a path whose
owners are teams only. That fails closed: GitHub's own enforcement would count the team.

Standard library only.
"""

import re


def parse(text):
    rules = []
    for raw in text.splitlines():
        line = raw.split(" #", 1)[0].strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        pattern, owners = parts[0], parts[1:]
        if not owners or pattern.startswith("!") or "[" in pattern or "]" in pattern:
            continue
        rules.append((pattern, owners))
    return rules


def _regex(pattern):
    directory = pattern.endswith("/")
    body = pattern.strip("/")
    anchored = pattern.startswith("/") or "/" in body
    out = ""
    i = 0
    while i < len(body):
        if body.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
        elif body.startswith("**", i):
            out += ".*"
            i += 2
        elif body[i] == "*":
            out += "[^/]*"
            i += 1
        elif body[i] == "?":
            out += "[^/]"
            i += 1
        else:
            out += re.escape(body[i])
            i += 1
    prefix = "^" if anchored else "^(?:.*/)?"
    tail = "/.*$" if directory else "(?:/.*)?$"
    return re.compile(prefix + out + tail)


def owners_for(path, rules):
    found = []
    for pattern, owners in rules:
        if _regex(pattern).match(path):
            found = owners
    return list(found)


def split_owners(owners):
    users, teams = [], []
    for owner in owners:
        if owner.startswith("@") and "/" in owner:
            teams.append(owner[1:])
        elif owner.startswith("@"):
            users.append(owner[1:])
    return users, teams


def approved_by_owners(paths, rules, reviews, head):
    """True if, for every path, a user owner's latest review is APPROVED on commit `head`.

    `reviews` is chronological: {"user", "state", "commit"}.
    """
    if not paths:
        return False
    latest = {}
    for review in reviews:
        if review.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[review.get("user")] = review
    for path in paths:
        users, _ = split_owners(owners_for(path, rules))
        if not any(
            latest.get(u, {}).get("state") == "APPROVED" and latest[u].get("commit") == head
            for u in users
        ):
            return False
    return True
