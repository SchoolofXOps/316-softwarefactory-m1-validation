#!/usr/bin/env python3
"""autonomy_events.py: the live side of factory/autonomy.yaml. GitHub in, records out.

  collect       what the merge policy needs besides the file, read live from the default branch:
                provenance (every commit that changed factory/autonomy.yaml, back to the oldest
                one that holds a merge grant, was merged through a pull request whose approved
                head has exactly the content on the branch, approved by a code owner with write
                access, listed in CODEOWNERS as it was BEFORE that change, which the pull request
                did not touch), those approvers as the owners, and every demotion record ever
                written on any commit of the file. A record that cannot be read is reported and
                ignored, unless it names a class: then it floors that class only.
  demote        after a push to the default branch: for each commit that says "This reverts commit
                X", if X was merged by the factory on its own (label `autonomy:merged` AND the
                bot's marker comment) less than the window ago, write one demotion record.
  incident      the same for an incident ticket (label `incident`, a line `Caused-by: #N`), timed
                from when the ticket was opened.
  record-merge  after an autonomous merge: the label and the marker comment (class, tier, level,
                grant) that a later revert is matched against.
  sample        after an autonomous merge: count the class's autonomous merges (the list of
                labelled pull requests, plus the one just merged, which the list can lag); the
                k-th is sampled when k is a multiple of N (FACTORY_AUDIT_EVERY, 5). A sampled
                merge gets an `autonomy:audit` ticket for a person to read.

Where a demotion lives, and why: a commit status (context factory/autonomy-demotion) on the commit
that holds the grant. GitHub keeps every status ever posted and has no way to delete one, and this
code reads all of them, not the latest. So a later status cannot clear an earlier record, and a
record can only lower a level (factory/autonomy.py). A record applies to the grant with the same
`approved_at`; the only way back up is a new grant in a reviewed pull request. Anyone who can write
statuses can add a record: that can only lower a level, which fails closed.

What this does not do: decide that a change was bad. The revert, or the incident ticket, is a
person's judgement (or a monitor's). This turns it into a demotion without asking anyone.

Usage:
  autonomy_events.py collect --repo R --branch B --out FILE
  autonomy_events.py demote --repo R --branch B --before SHA --after SHA [--window 7d] [--run-url U]
  autonomy_events.py incident --repo R --branch B --issue N [--window 7d] [--run-url U]
  autonomy_events.py record-merge --repo R --pr N --class C --tier T --level L --grant G --run-url U
  autonomy_events.py sample --repo R --pr N --class C [--every 5] [--run-url U]
Environment: GH_TOKEN. Exit 0 done, 1 GitHub could not be read, 2 usage. Standard library only.
"""

import argparse
import base64
import json
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import autonomy  # noqa: E402
import codeowners  # noqa: E402

BOT = "github-actions[bot]"
FILE_PATH = "factory/autonomy.yaml"
MERGED_LABEL = "autonomy:merged"
AUDIT_LABEL = "autonomy:audit"
INCIDENT_LABEL = "incident"
HISTORY_LIMIT = 100
REVERT = re.compile(r"^This reverts commit ([0-9a-f]{40})\b", re.M)
CAUSED_BY = re.compile(r"^Caused-by: #([1-9][0-9]{0,8})\s*$", re.M)
MARKER = re.compile(
    r"^<!-- factory:autonomy merged class=([a-z-]+) tier=([a-z]+) level=([a-z]+) grant=(\S+) -->$"
)


def merge_marker(klass, tier, level, grant):
    return f"<!-- factory:autonomy merged class={klass} tier={tier} level={level} grant={grant} -->"


def parse_marker(text):
    match = MARKER.match(str(text or "").split("\n", 1)[0].strip())
    if not match:
        return None
    return {"class": match[1], "tier": match[2], "level": match[3], "grant": match[4]}


def _time(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _labels(item):
    return {x.get("name") for x in (item or {}).get("labels") or [] if isinstance(x, dict)}


def _list(value):
    return value if isinstance(value, list) else []


# --- collect --------------------------------------------------------------------------------------


def _history(api, repo, branch, limit=HISTORY_LIMIT):
    return _list(api(f"repos/{repo}/commits?path={FILE_PATH}&sha={branch}&per_page={limit}"))


OWNERS_FILE = ".github/CODEOWNERS"
WRITERS = {"write", "maintain", "admin"}


def _file_at(api, repo, path, ref):
    """{"sha", "text"} of PATH at REF, or None when the file is not there or cannot be read."""
    try:
        got = api(f"repos/{repo}/contents/{path}?ref={ref}")
    except RuntimeError as error:
        if "404" in str(error) or "Not Found" in str(error):
            return None
        raise
    if not isinstance(got, dict) or not isinstance(got.get("sha"), str):
        return None
    try:
        text = base64.b64decode(str(got.get("content") or ""), validate=False).decode()
    except (ValueError, UnicodeDecodeError):
        return None
    return {"sha": got["sha"], "text": text}


def _holds_merge(text):
    """True if the file text grants merge anywhere, or cannot be read (fail closed)."""
    grants = autonomy.loads(text)
    return bool(grants.errors) or any(g.level == "merge" for g in grants.all())


_LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
_ASSOCIATIONS = {"OWNER", "MEMBER", "COLLABORATOR", "CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR",
                 "FIRST_TIMER", "MANNEQUIN", "NONE"}  # fmt: skip
_ROLES = {"admin", "maintain", "write", "triage", "read", "none"}


def _status(error):
    """The text HTTP 403 for a failed `gh api` call that says so, else "error". Never the error text."""
    found = re.search(r"HTTP (\d{3})", str(error))
    return f"HTTP {found[1]}" if found else "error"


def _role_of(access):
    """role_name, or the older permission field when role_name is absent; "" when neither is a
    known role."""
    if not isinstance(access, dict):
        return ""
    for key in ("role_name", "permission"):
        value = access.get(key)
        if isinstance(value, str) and value in _ROLES:
            return value
    return ""


def _approvers(api, repo, rules, reviews, head):
    """(logins, reasons). Logins: latest review APPROVED at HEAD, a code owner of the file in
    RULES, and the repository permission of the account is write, maintain or admin. The review's
    author_association does not decide: for an organisation whose members keep membership private
    GitHub reports a maintainer as CONTRIBUTOR to the workflow token. Reasons: one fixed-form
    line per code owner who does not count, so a failure shows in the log. Fails closed."""
    users, _ = codeowners.split_owners(codeowners.owners_for(FILE_PATH, rules))
    latest = {}
    for item in reviews:
        if item.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[item.get("user")] = item
    found, reasons = [], {}
    for login in users:
        if not _LOGIN.fullmatch(login or ""):
            reasons["(invalid login)"] = "not a valid GitHub login"
            continue
        item = latest.get(login)
        if not item:
            reasons[login] = "no review"
            continue
        if item.get("state") != "APPROVED":
            reasons[login] = "latest review is not an approval"
            continue
        if item.get("commit") != head:
            reasons[login] = "not approved at the final commit"
            continue
        association = str(item.get("association") or "NONE").upper()
        association = association if association in _ASSOCIATIONS else "other"
        try:
            role = _role_of(api(f"repos/{repo}/collaborators/{login}/permission"))
        except RuntimeError as error:
            reasons[login] = f"permission lookup failed: {_status(error)}"
            continue
        if role in WRITERS:
            found.append(login)
        else:
            reasons[login] = f"association {association} and permission {role or 'unknown'}"
    return found, reasons


def _verify(api, repo, branch, commit, blobs):
    """(approvers, "") if COMMIT's change to the file is exactly what a code owner approved in a
    merged pull request, else ([], why). The code owners are those of the repository as it was
    before the commit, and the pull request must not have touched CODEOWNERS."""
    sha = commit.get("sha")
    short = str(sha)[:7]
    merged = [p for p in _list(api(f"repos/{repo}/commits/{sha}/pulls"))
              if p.get("merged_at") and (p.get("base") or {}).get("ref") == branch]  # fmt: skip
    if not merged:
        return [], f"the change {short} to {FILE_PATH} was not merged through a pull request"
    pr = merged[0]
    number, head = pr.get("number"), (pr.get("head") or {}).get("sha")
    approved = _file_at(api, repo, FILE_PATH, head) if head else None
    if not approved or approved["sha"] != blobs[sha]["sha"]:
        return [], (f"the content of {FILE_PATH} at {short} is not the content approved in "
                    f"#{number} at its final commit")  # fmt: skip
    detail = api(f"repos/{repo}/commits/{sha}")
    parents = detail.get("parents") if isinstance(detail, dict) else None
    if not parents or not parents[0].get("sha"):
        return [], f"the parent of {short} is not known, so its code owners are not known"
    before = _file_at(api, repo, OWNERS_FILE, parents[0]["sha"])
    after = _file_at(api, repo, OWNERS_FILE, sha)
    touched = [f.get("filename") for f in _list(api(f"repos/{repo}/pulls/{number}/files"))]
    if (
        before is None
        or after is None
        or before["sha"] != after["sha"]
        or any(str(f).rsplit("/", 1)[-1] == "CODEOWNERS" for f in touched)
    ):
        return [], (f"#{number} changed CODEOWNERS, or CODEOWNERS before it cannot be read: a "
                    "change cannot choose its own approvers")  # fmt: skip
    rules = codeowners.parse(before["text"])
    reviews = [
        {
            "user": (r.get("user") or {}).get("login"),
            "state": r.get("state"),
            "commit": r.get("commit_id"),
            "association": r.get("author_association"),
        }  # fmt: skip
        for r in _list(api(f"repos/{repo}/pulls/{number}/reviews?per_page=100"))
    ]
    owners, reasons = _approvers(api, repo, rules, reviews, head)
    if not owners:
        why = "; ".join(f"{login}: {reason}" for login, reason in reasons.items())
        return [], (f"no code owner with write access approved #{number} at its final commit "
                    f"(owners as before the change){': ' + why if why else ''}")  # fmt: skip
    return owners, f"#{number}"


def collect(api, repo, branch, rules=None):
    """Provenance of factory/autonomy.yaml, and every demotion record, read live.

    Provenance holds when EVERY commit of the file back to the oldest one that holds a `merge`
    grant (or a file that cannot be read) was merged through a pull request whose approved head
    has exactly the file's content on the branch, approved by a code owner (CODEOWNERS as it was
    before the change, which the pull request did not touch) who has write access.
    `rules` is accepted for the old command line and is not used.
    """
    live = {"provenance_ok": False, "provenance": "", "owners": [], "demotions": [],
            "unreadable_records": [], "grant_commit": None, "pr": None}  # fmt: skip
    commits = _history(api, repo, branch)
    for commit in commits[:HISTORY_LIMIT]:
        statuses = _list(api(f"repos/{repo}/commits/{commit.get('sha')}/statuses?per_page=100"))
        for status in statuses:
            if status.get("context") != autonomy.DEMOTION_CONTEXT:
                continue
            text = status.get("description") or ""
            record = autonomy.parse_demotion(text)
            if record:
                live["demotions"].append(record)
                continue
            live["unreadable_records"].append(text)
            klass, tier = autonomy.scope_of_unreadable(text)
            if klass:
                live["demotions"].append({"unreadable": text, "class": klass, "tier": tier})
    if not commits:
        live["provenance"] = f"no history of {FILE_PATH} on {branch}"
        return live
    if len(commits) >= HISTORY_LIMIT:
        live["provenance"] = f"the history of {FILE_PATH} is {HISTORY_LIMIT} commits or more"
        return live
    live["grant_commit"] = commits[0].get("sha")
    blobs, oldest = {}, 0
    for index, commit in enumerate(commits):
        got = _file_at(api, repo, FILE_PATH, commit.get("sha"))
        blobs[commit.get("sha")] = got
        if got is None or _holds_merge(got["text"]):
            oldest = index
    owners = []
    for commit in commits[: oldest + 1]:
        if blobs[commit.get("sha")] is None:
            live["provenance"] = f"{FILE_PATH} cannot be read at {str(commit.get('sha'))[:7]}"
            live["owners"] = []
            return live
        found, why = _verify(api, repo, branch, commit, blobs)
        if not found:
            live["provenance"], live["owners"] = why, []
            return live
        if commit is commits[0]:
            live["pr"] = int(why.lstrip("#"))
        owners += [o for o in found if o not in owners]
    live["owners"] = owners
    live["provenance_ok"] = True
    live["provenance"] = (f"#{live['pr']} was approved by a code owner at its final commit"
                          + (f"; {oldest + 1} changes checked back to the oldest merge grant"
                             if oldest else ""))  # fmt: skip
    return live


# --- demote ---------------------------------------------------------------------------------------


def find_reverts(commits):
    found = []
    for commit in commits:
        for sha in REVERT.findall(str(commit.get("message") or "")):
            if sha not in found:
                found.append(sha)
    return found


def _marker_of(api, repo, number):
    for c in _list(api(f"repos/{repo}/issues/{number}/comments?per_page=100")):
        if (c.get("user") or {}).get("login") == BOT:
            marker = parse_marker(c.get("body"))
            if marker:
                return marker
    return None


def _demote_for(api, repo, branch, pr, at, window, run_url, cause):
    number = pr.get("number")
    marker = _marker_of(api, repo, number) if MERGED_LABEL in _labels(pr) else None
    if not marker or (pr.get("base") or {}).get("ref") != branch:
        return {"action": "not an autonomous merge", "pr": number, "cause": cause}
    merged, at = _time(pr.get("merged_at")), _time(at) if isinstance(at, str) else at
    if not merged or not at or not 0 <= (at - merged).total_seconds() <= window:
        return {"action": "outside the window", "pr": number, "cause": cause}
    record = {
        "class": marker["class"],
        "tier": marker["tier"],
        "from": marker["level"],
        "to": autonomy.one_below(marker["level"]),
        "grant": marker["grant"],
        "pr": number,
    }
    text = autonomy.format_demotion(record)
    if autonomy.parse_demotion(text) is None:
        return {"action": "the marker is not a level that can drop", "pr": number, "cause": cause}
    history = _history(api, repo, branch, limit=1)
    if not history:
        return {"action": "no grant commit", "pr": number, "cause": cause}
    grant_commit = history[0].get("sha")
    existing = _list(api(f"repos/{repo}/commits/{grant_commit}/statuses?per_page=100"))
    if any(s.get("context") == autonomy.DEMOTION_CONTEXT and s.get("description") == text
           for s in existing):  # fmt: skip
        return {"action": "already demoted", "pr": number, "record": record, "cause": cause}
    api(f"repos/{repo}/statuses/{grant_commit}", "POST",
        {"state": "failure", "context": autonomy.DEMOTION_CONTEXT, "description": text,
         "target_url": run_url})  # fmt: skip
    api(f"repos/{repo}/issues/{number}/comments", "POST", {"body": (
        f"## Autonomy: demoted\n\n`{record['class']}` at tier `{record['tier']}` drops from "
        f"`{record['from']}` to `{record['to']}`, because of {cause}, "
        f"{int((at - merged).total_seconds() // 60)} minutes after this was merged on its own.\n\n"
        f"The record is a commit status on {grant_commit[:12]} ({autonomy.DEMOTION_CONTEXT}). It "
        "only lowers the level. To raise it again, a code owner approves a new grant in "
        f"`{FILE_PATH}`. Run: {run_url}\n")})  # fmt: skip
    return {"action": "demoted", "pr": number, "record": record, "cause": cause}


def demote(api, repo, branch, commits, window, now, run_url):
    done = []
    for sha in find_reverts(commits):
        pulls = [p for p in _list(api(f"repos/{repo}/commits/{sha}/pulls")) if p.get("merged_at")]
        if not pulls:
            done.append({"action": "not an autonomous merge", "pr": None, "cause": sha[:12]})
            continue
        done.append(_demote_for(api, repo, branch, pulls[0], now, window, run_url,
                                f"the revert of {sha[:12]}"))  # fmt: skip
    return done


def incident(api, repo, branch, number, window, run_url):
    issue = api(f"repos/{repo}/issues/{number}")
    if not isinstance(issue, dict) or INCIDENT_LABEL not in _labels(issue):
        return [{"action": "not an incident", "issue": number}]
    match = CAUSED_BY.search(str(issue.get("body") or ""))
    if not match:
        return [{"action": "names no pull request", "issue": number}]
    pr = api(f"repos/{repo}/pulls/{match[1]}")
    if not isinstance(pr, dict):
        return [{"action": "not an autonomous merge", "issue": number}]
    return [_demote_for(api, repo, branch, pr, issue.get("created_at"), window, run_url,
                        f"incident #{number}")]  # fmt: skip


# --- record a merge, and sample -------------------------------------------------------------------


def record_merge(api, repo, pr, klass, tier, level, grant, run_url):
    api(f"repos/{repo}/issues/{pr}/labels", "POST", {"labels": [MERGED_LABEL]})
    api(f"repos/{repo}/issues/{pr}/comments", "POST", {"body": (
        merge_marker(klass, tier, level, grant) + "\n## Autonomy: merged without human review\n\n"
        f"`{klass}` is at `{level}` for tier `{tier}` in `{FILE_PATH}` (grant of {grant}), every "
        "gate passed on this commit, and the merge policy said `merge_without_human_review`. "
        "A revert of this change, or an incident that names it, inside the window drops the "
        f"class one level. Run: {run_url}\n")})  # fmt: skip


def audit_body(pr, klass, k, every):
    return (
        f"Sampling audit: one autonomous merge in {every} is read by a person. #{pr} is "
        f"autonomous `{klass}` merge number {k}, so it is this one "
        f"(1 in {every}).\n\nRead it as if you were asked to approve it:\n\n"
        "- [ ] the change is what the title says, and nothing else\n"
        "- [ ] the release notes of the new version: anything that changes behaviour we rely on\n"
        "- [ ] the gates that ran, and what they could not see\n"
        "- [ ] would you have merged it? If not, revert it: a revert inside the window demotes "
        "the class\n\nClose this ticket with one line on what you found, even if it is nothing.\n"
    )


def sample(api, repo, pr, klass, every, run_url):
    items = _list(api(f"repos/{repo}/issues?labels={MERGED_LABEL}&state=all&per_page=100"))
    numbers = {i.get("number") for i in items
               if i.get("pull_request") and f"class:{klass}" in _labels(i)}  # fmt: skip
    # The list can lag a label added a second ago (seen live): the merge just made always counts.
    k = len(numbers | {pr})
    result = {"pr": pr, "class": klass, "k": k, "every": every,
              "sampled": autonomy.sample_due(k, every), "issue": None}  # fmt: skip
    if result["sampled"]:
        made = api(f"repos/{repo}/issues", "POST", {
            "title": f"Sampling audit: read #{pr} ({klass}, 1 in {every})",
            "body": audit_body(pr, klass, k, every) + f"\nRun: {run_url}\n",
            "labels": [AUDIT_LABEL]})  # fmt: skip
        result["issue"] = (made or {}).get("number")
        api(f"repos/{repo}/issues/{pr}/comments", "POST", {"body": (
            f"Sampled for a person to read: #{result['issue']} (autonomous `{klass}` merge "
            f"number {k}, 1 in {every}).\n")})  # fmt: skip
    return result


# --- GitHub through gh ----------------------------------------------------------------------------


def gh_api(path, method="GET", fields=None):
    cmd = ["gh", "api", "-X", method, path]
    if method == "GET":
        cmd.insert(2, "--paginate")
    for key, value in (fields or {}).items():
        for item in value if isinstance(value, list) else [value]:
            cmd += ["-f", f"{key}{'[]' if isinstance(value, list) else ''}={item}"]
    done = subprocess.run(cmd, capture_output=True, text=True)
    if done.returncode != 0:
        raise RuntimeError(f"gh api {method} {path.split('?')[0]} failed: {done.stderr.strip()}")
    decoder, text, out, i = json.JSONDecoder(), done.stdout.strip(), [], 0
    while i < len(text):
        value, i = decoder.raw_decode(text, i)
        out.append(value)
        while i < len(text) and text[i].isspace():
            i += 1
    if len(out) > 1 and all(isinstance(x, list) for x in out):
        return [item for page in out for item in page]
    return out[0] if out else None


def _commits_between(api, repo, before, after):
    if not before or set(before) == {"0"}:
        one = api(f"repos/{repo}/commits/{after}")
        return [{"sha": one.get("sha"), "message": (one.get("commit") or {}).get("message")}]
    compare = api(f"repos/{repo}/compare/{before}...{after}") or {}
    return [{"sha": c.get("sha"), "message": (c.get("commit") or {}).get("message")}
            for c in compare.get("commits") or []]  # fmt: skip


def main(argv=None, api=gh_api, now=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect")
    d = sub.add_parser("demote")
    i = sub.add_parser("incident")
    r = sub.add_parser("record-merge")
    s = sub.add_parser("sample")
    for p in (c, d, i, r, s):
        p.add_argument("--repo", required=True)
        p.add_argument("--run-url", default="")
    for p in (c, d, i):
        p.add_argument("--branch", required=True)
    c.add_argument("--codeowners", default="", help="not used any more; kept for old callers")
    c.add_argument("--out", required=True)
    d.add_argument("--before", required=True)
    d.add_argument("--after", required=True)
    for p in (d, i):
        p.add_argument("--window", default="")
    i.add_argument("--issue", required=True, type=int)
    for p in (r, s):
        p.add_argument("--pr", required=True, type=int)
        p.add_argument("--class", dest="klass", required=True)
    r.add_argument("--tier", required=True)
    r.add_argument("--level", required=True)
    r.add_argument("--grant", required=True)
    s.add_argument("--every", default="")
    args = parser.parse_args(argv)
    now = now or datetime.now(UTC)
    try:
        if args.cmd == "collect":
            result = collect(api, args.repo, args.branch)
            Path(args.out).write_text(json.dumps(result, indent=2) + "\n")
        elif args.cmd == "demote":
            commits = _commits_between(api, args.repo, args.before, args.after)
            result = demote(api, args.repo, args.branch, commits,
                            autonomy.window_seconds(args.window), now, args.run_url)  # fmt: skip
        elif args.cmd == "incident":
            result = incident(api, args.repo, args.branch, args.issue,
                              autonomy.window_seconds(args.window), args.run_url)  # fmt: skip
        elif args.cmd == "record-merge":
            record_merge(api, args.repo, args.pr, args.klass, args.tier, args.level, args.grant,
                         args.run_url)  # fmt: skip
            result = {"pr": args.pr, "recorded": True}
        else:
            result = sample(api, args.repo, args.pr, args.klass,
                            autonomy.audit_every(args.every), args.run_url)  # fmt: skip
    except (RuntimeError, ValueError, OSError) as error:
        print(f"autonomy_events: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
