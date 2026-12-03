#!/usr/bin/env python3
"""ticket_source.py: turn what happens outside the factory into tickets, one ticket per problem.

Two sources, one rule.

  monitor   reads a log of JSON lines and counts matching events in a time window. When the count
            reaches the threshold it files a ticket. When the problem comes back, it comments on
            that same ticket. It never files a second one while the first is open.
              rule booking-5xx        CourseFlow's request log: POST /api/workshops/{id}/bookings
                                      answered with a 5xx. A 409 (full, already booked) is the app
                                      saying no correctly and does not count.
              rule factory-run-failed the factory's own ledger (Module 11): a call that did not
                                      exit 0. Tickets get `source:factory`, which explore skips: a
                                      person decides what to do about them.
  feedback  reads GET /api/feedback from the app (as an organizer) and files one ticket per kind
            of feedback. Another person saying the same thing becomes a comment on that ticket.

How "the same problem" is found: a fingerprint, stored in a hidden marker on the FIRST line of the
ticket body (and of every comment this script writes), and found through the GitHub API every
time. Nothing is remembered on disk, so a second laptop, a restart or a cron job finds the same
ticket. Only open tickets that carry the source's label AND were filed by the account this script
runs as are trusted: anyone can paste a marker into an issue, nobody else can file as you.
  monitor   sha256("monitor", rule, route template, status class): no workshop id, no count, no
            time. Errors on workshop 2 and workshop 17 are one problem.
  feedback  sha256("feedback", page, the text in lower case with punctuation and extra space
            removed). Exact after normalising: "no date!" and "No date" match, a reworded
            complaint does not. The deep dive discusses the trade-off.
Each marker also says what it has already covered (the last error's time, or the feedback ids),
so reading the same log or the same rows again adds nothing.

The app never holds a GitHub token. This script runs next to it with YOUR `gh` login.

Every time-bound value is a parameter. Defaults are the real values; the lab passes short ones.
  --threshold  5 errors        (lab: 3)
  --window     600 seconds     (lab: 120)
  --watch      off; with --watch, check again every --interval seconds (real 60)
  --max-new    3 tickets       at most this many NEW feedback tickets in one run. Anyone who can
                               reach the app can write feedback, and every ticket starts an
                               explore run, so the rest is reported as deferred and the next run
                               files the next batch. Comments on a known ticket do not count.

Usage:
  ticket_source.py monitor  --log FILE --repo OWNER/REPO [--rule booking-5xx|factory-run-failed]
                            [--threshold N] [--window SECONDS] [--watch] [--interval SECONDS]
  ticket_source.py feedback --app URL --repo OWNER/REPO [--as USER] [--max-new N]
Output: one JSON object per check (monitor) or a JSON list (feedback): what was done.
Exit:   0 done (filed, commented or quiet), 1 gh or the app failed, 2 usage error.
Standard library only; it calls the `gh` command line tool.
"""

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import UTC, datetime, timedelta

DEFAULTS = {"threshold": 5, "window": 600, "interval": 60, "max_new": 3}
MARKER_PREFIX = "<!-- factory-ticket "
MARKER_RE = re.compile(r"^<!-- factory-ticket ((?:[a-z_]+=[A-Za-z0-9:,._+-]*\s?)*)-->$")
MAX_QUOTE = 2000
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"\+?\d(?:[ .()-]?\d){7,}")  # eight or more digits, with the usual separators
BOOKING_PATH = re.compile(r"^/api/workshops/\d+/bookings/?$")

RULES = {
    "booking-5xx": {
        "source": "monitor",
        "label": "source:monitor",
        "key": ("POST /api/workshops/{id}/bookings", "5xx"),
        "title": "Booking requests fail with server errors",
        "what": "server errors (5xx) on `POST /api/workshops/{id}/bookings`",
    },
    "factory-run-failed": {
        "source": "factory",
        "label": "source:factory",
        "key": ("factory run", "exit != 0"),
        "title": "Factory runs are failing",
        "what": "factory agent calls in the ledger that did not exit 0",
    },
}
FEEDBACK_LABEL = "source:feedback"


# --- fingerprints and markers --------------------------------------------------------------------


def _hash(*parts):
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:16]


def monitor_fingerprint(rule):
    return _hash("monitor", rule, *RULES[rule]["key"])


def normalise(text):
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text.lower()).split())


def feedback_fingerprint(page, text):
    return _hash("feedback", page.strip() or "/", normalise(text))


def marker(fields):
    body = " ".join(f"{k}={v}" for k, v in fields.items())
    return f"{MARKER_PREFIX}{body} -->"


def read_marker(text):
    """The marker on the first line of `text`, as a dict, or None. Nowhere else counts."""
    first = (text or "").split("\n", 1)[0].strip()
    found = MARKER_RE.match(first)
    if not found:
        return None
    return dict(pair.split("=", 1) for pair in found.group(1).split())


def quote_untrusted(text):
    """Text someone else wrote, made inert for a ticket: no HTML comment (so no marker), no
    @mention, no way out of the code block it is shown in, and a bounded length. E-mail addresses
    and long numbers are removed: the ticket is public. (Names and other personal details typed
    in words are not found; the button tells people not to write them.)"""
    text = str(text)[:MAX_QUOTE]
    text = EMAIL.sub("[e-mail removed]", text)
    text = PHONE.sub("[number removed]", text)
    text = text.replace("<", "&lt;").replace(">", "&gt;").replace("@", "@​")
    text = text.replace("`", "'")
    return "```text\n" + text + "\n```"


def safe_page(page):
    """A page path someone else sent, reduced to characters a path needs."""
    return re.sub(r"[^A-Za-z0-9/_.-]", "", str(page))[:100] or "/"


# --- reading logs --------------------------------------------------------------------------------


def parse_lines(lines):
    records = []
    for line in lines:
        try:
            record = json.loads(line)
        except (ValueError, TypeError):
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _time(value):
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _matches(rule, record):
    if rule == "booking-5xx":
        status = record.get("status")
        return (
            record.get("event") == "request"
            and record.get("method") == "POST"
            and BOOKING_PATH.match(str(record.get("path", "")))
            and isinstance(status, int)
            and 500 <= status <= 599
        )
    if rule == "factory-run-failed":
        code = record.get("exit_code")
        return "at" in record and isinstance(code, int) and code != 0
    raise ValueError(f"unknown rule: {rule}")


def matching_times(rule, records):
    times = []
    for record in records:
        if _matches(rule, record):
            moment = _time(record.get("ts", record.get("at")))
            if moment:
                times.append(moment)
    return sorted(times)


def breach(times, now, window, threshold, after=None):
    """The matching times inside the window (and after `after`), if there are enough of them."""
    start = now - timedelta(seconds=window)
    inside = [t for t in times if start < t <= now and (after is None or t > after)]
    return inside if len(inside) >= threshold else []


# --- GitHub, through gh --------------------------------------------------------------------------


class GhError(RuntimeError):
    pass


class GitHub:
    def __init__(self, repo):
        self.repo = repo
        self._me = None

    def _gh(self, *args):
        done = subprocess.run(["gh", *args], capture_output=True, text=True, check=False)
        if done.returncode != 0:
            raise GhError(f"gh {args[0]} failed: {done.stderr.strip()[:300]}")
        return done.stdout

    def _json(self, *args):
        out = self._gh(*args).strip()
        return json.loads(out) if out else None

    def me(self):
        if self._me is None:
            self._me = self._json("api", "user")["login"]
        return self._me

    def ensure_labels(self, names):
        for name in names:
            self._gh("label", "create", name, "--repo", self.repo, "--force",
                     "--description", "Filed by factory/ticket_source.py")  # fmt: skip

    def open_issues(self, label, creator):
        path = f"repos/{self.repo}/issues?state=open&labels={label}&creator={creator}&per_page=100"
        rows = []
        for page in self._json("api", path, "--paginate", "--slurp") or []:
            rows += page
        return [
            {"number": r["number"], "body": r.get("body") or "", "user": r["user"]["login"]}
            for r in rows
            if "pull_request" not in r
        ]

    def comments(self, number):
        path = f"repos/{self.repo}/issues/{number}/comments?per_page=100"
        rows = []
        for page in self._json("api", path, "--paginate", "--slurp") or []:
            rows += page
        return [{"body": r.get("body") or "", "user": r["user"]["login"]} for r in rows]

    def _post(self, path, fields):
        with tempfile.TemporaryDirectory() as tmp:
            args = ["api", "-X", "POST", path]
            for key, value in fields.items():
                if isinstance(value, list):
                    for item in value:
                        args += ["-f", f"{key}[]={item}"]
                    continue
                name = f"{tmp}/{key}.txt"
                with open(name, "w", encoding="utf-8") as handle:
                    handle.write(value)
                args += ["-F", f"{key}=@{name}"]
            return self._json(*args)

    def create_issue(self, title, body, labels):
        return self._post(f"repos/{self.repo}/issues",
                          {"title": title, "body": body, "labels": labels})["number"]  # fmt: skip

    def comment(self, number, body):
        self._post(f"repos/{self.repo}/issues/{number}/comments", {"body": body})


def _trusted_entries(gh, label, fingerprint):
    """(number, [markers]) of the open ticket with this fingerprint that this account filed."""
    me = gh.me()
    for found in sorted(gh.open_issues(label, me), key=lambda i: i["number"]):
        if found["user"] != me:
            continue
        head = read_marker(found["body"])
        if not head or head.get("fingerprint") != fingerprint:
            continue
        markers = [head]
        for comment in gh.comments(found["number"]):
            if comment["user"] == me:
                seen = read_marker(comment["body"])
                if seen and seen.get("fingerprint") == fingerprint:
                    markers.append(seen)
        return found["number"], markers
    return None, []


def _stamp(moment):
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


# --- the monitor ---------------------------------------------------------------------------------


def run_monitor(gh, rule, records, now, window, threshold):
    spec = RULES[rule]
    fp = monitor_fingerprint(rule)
    gh.ensure_labels([spec["label"]])
    number, markers = _trusted_entries(gh, spec["label"], fp)
    lasts = [_time(m["last"]) for m in markers if m.get("last")]
    after = max([t for t in lasts if t], default=None)
    hits = breach(matching_times(rule, records), now, window, threshold, after)
    if not hits:
        return {"action": "quiet", "rule": rule, "issue": number, "fingerprint": fp}
    fields = {"fingerprint": fp, "source": spec["source"], "rule": rule, "last": _stamp(hits[-1])}
    summary = (
        f"{len(hits)} {spec['what']} between {_stamp(hits[0])} and {_stamp(hits[-1])} "
        f"(threshold {threshold} in {window} seconds)."
    )
    if number is None:
        body = "\n".join(
            [
                marker(fields),
                f"The monitor saw {summary}",
                "",
                "Filed by `factory/ticket_source.py monitor`. When this happens again, the monitor "
                "adds a comment here instead of filing another ticket. The explore workflow "
                "checks the claim against the code and labels this ticket."
                if spec["source"] == "monitor"
                else "Filed by `factory/ticket_source.py monitor` about the factory's own runs. "
                "No workflow starts from this ticket: a person reads it.",
            ]
        )
        number = gh.create_issue(spec["title"], body, [spec["label"]])
        return {"action": "filed", "rule": rule, "issue": number, "count": len(hits),
                "fingerprint": fp}  # fmt: skip
    gh.comment(number, f"{marker(fields)}\nIt happened again: {summary}")
    return {"action": "commented", "rule": rule, "issue": number, "count": len(hits),
            "fingerprint": fp}  # fmt: skip


# --- feedback ------------------------------------------------------------------------------------


def run_feedback(gh, items, max_new=DEFAULTS["max_new"]):
    groups = {}
    for row in sorted(items, key=lambda r: int(r["id"])):
        fp = feedback_fingerprint(str(row.get("page") or "/"), str(row.get("text") or ""))
        groups.setdefault(fp, []).append(row)
    if not groups:
        return []
    gh.ensure_labels([FEEDBACK_LABEL])
    results = []
    filed, deferred = 0, 0
    for fp, rows in groups.items():
        number, markers = _trusted_entries(gh, FEEDBACK_LABEL, fp)
        known = set()
        for m in markers:
            known.update(x for x in m.get("ids", "").split(",") if x)
        new = [r for r in rows if str(r["id"]) not in known]
        if not new:
            results.append({"action": "quiet", "issue": number, "fingerprint": fp})
            continue
        if number is None and filed >= max_new:
            deferred += 1  # the next run files it: nothing was written about these rows
            continue
        ids = ",".join(str(r["id"]) for r in new)
        fields = {"fingerprint": fp, "source": "feedback", "ids": ids}
        page = str(new[0].get("page") or "/")
        if number is None:
            text = str(new[0].get("text") or "")
            title = "Feedback: " + " ".join(normalise(text).split()[:8])
            body = "\n".join(
                [
                    marker(fields),
                    f"Feedback from the button on `{safe_page(page)}` "
                    f"({len(new)} report(s), ids {ids}). What the person wrote:",
                    "",
                    quote_untrusted(text),
                    "",
                    "Filed by `factory/ticket_source.py feedback`. The same feedback again "
                    "becomes a comment here. The explore workflow checks the claim against the "
                    "code and labels this ticket.",
                ]
            )
            number = gh.create_issue(title[:120], body, [FEEDBACK_LABEL])
            filed += 1
            results.append({"action": "filed", "issue": number, "ids": ids, "fingerprint": fp})
        else:
            gh.comment(number, f"{marker(fields)}\n{len(new)} more report(s) of the same "
                               f"feedback (ids {ids}).")  # fmt: skip
            results.append({"action": "commented", "issue": number, "ids": ids, "fingerprint": fp})
    if deferred:
        results.append({"action": "deferred", "count": deferred})
    return results


def fetch_feedback(app, user):
    request = urllib.request.Request(app.rstrip("/") + "/api/feedback", headers={"X-User": user})
    with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 (your own app)
        return json.loads(response.read())


# --- command line --------------------------------------------------------------------------------


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("monitor")
    m.add_argument("--log", required=True)
    m.add_argument("--repo", required=True)
    m.add_argument("--rule", choices=sorted(RULES), default="booking-5xx")
    m.add_argument("--threshold", type=int, default=DEFAULTS["threshold"])
    m.add_argument("--window", type=int, default=DEFAULTS["window"])
    m.add_argument("--watch", action="store_true")
    m.add_argument("--interval", type=int, default=DEFAULTS["interval"])
    f = sub.add_parser("feedback")
    f.add_argument("--app", required=True)
    f.add_argument("--repo", required=True)
    f.add_argument("--as", dest="user", default="olivia", help="an organizer of the app")
    f.add_argument("--max-new", type=int, default=DEFAULTS["max_new"],
                   help="most new tickets filed in one run")  # fmt: skip
    return parser


def _monitor_once(gh, args):
    with open(args.log, encoding="utf-8", errors="replace") as handle:
        records = parse_lines(handle)
    return run_monitor(gh, args.rule, records, datetime.now(UTC), args.window, args.threshold)


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.cmd == "monitor" and (args.threshold < 1 or args.window < 1 or args.interval < 1):
        print(
            "ticket_source: --threshold, --window and --interval must be 1 or more", file=sys.stderr
        )
        return 2
    if args.cmd == "feedback" and args.max_new < 1:
        print("ticket_source: --max-new must be 1 or more", file=sys.stderr)
        return 2
    gh = GitHub(args.repo)
    try:
        if args.cmd == "feedback":
            items = fetch_feedback(args.app, args.user)
            print(json.dumps(run_feedback(gh, items, args.max_new)))
            return 0
        while True:
            print(json.dumps(_monitor_once(gh, args)), flush=True)
            if not args.watch:
                return 0
            time.sleep(args.interval)
    except GhError as error:
        print(f"ticket_source: {error}", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"ticket_source: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
