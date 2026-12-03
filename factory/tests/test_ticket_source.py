"""Module 12: the monitor and the feedback button as ticket sources (factory/ticket_source.py).

One rule for both: a problem gets ONE ticket. When it comes back, the same ticket gets a comment.
The ticket is found through the API by a fingerprint in a hidden marker on the first line of its
body, never by local state only, and only among tickets this source's own account filed with the
source label. The tests use an in-memory stand-in for GitHub; one test runs the command line with
a stub `gh` on PATH.
"""

import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "factory"))
import ticket_source as ts  # noqa: E402

ME = "learner"
NOW = datetime(2026, 12, 3, 10, 0, 0, tzinfo=UTC)


class FakeGitHub:
    """The calls ticket_source makes, kept in memory."""

    def __init__(self, me=ME):
        self.login = me
        self.issues = []  # {number, title, body, labels, user, state, comments: [{body, user}]}
        self.created_labels = set()
        self.calls = []

    def me(self):
        return self.login

    def ensure_labels(self, names):
        self.created_labels.update(names)

    def open_issues(self, label, creator):
        self.calls.append(("open_issues", label, creator))
        return [
            {"number": i["number"], "body": i["body"], "user": i["user"]}
            for i in self.issues
            if i["state"] == "open" and label in i["labels"] and i["user"] == creator
        ]

    def comments(self, number):
        return [dict(c) for c in self._get(number)["comments"]]

    def create_issue(self, title, body, labels):
        number = len(self.issues) + 1
        self.issues.append(
            {"number": number, "title": title, "body": body, "labels": list(labels),
             "user": self.login, "state": "open", "comments": []}
        )  # fmt: skip
        return number

    def comment(self, number, body):
        self._get(number)["comments"].append({"body": body, "user": self.login})

    def _get(self, number):
        return next(i for i in self.issues if i["number"] == number)


def request_line(ts_, status, path="/api/workshops/2/bookings", method="POST"):
    record = {"ts": ts_.isoformat(), "event": "request", "method": method, "path": path,
              "status": status, "duration_ms": 3.1}  # fmt: skip
    return json.dumps(record)


def burst(start, n, status=500, step=5, path="/api/workshops/2/bookings"):
    return [request_line(start + timedelta(seconds=i * step), status, path) for i in range(n)]


# --- fingerprints and markers ---------------------------------------------------------------------


def test_the_fingerprint_is_stable_and_ignores_the_workshop_id_count_and_time():
    a = ts.monitor_fingerprint("booking-5xx")
    assert a == ts.monitor_fingerprint("booking-5xx")
    assert len(a) == 16 and all(c in "0123456789abcdef" for c in a)
    assert a != ts.monitor_fingerprint("factory-run-failed")


def test_feedback_fingerprint_normalises_case_space_and_punctuation_but_not_the_page():
    one = ts.feedback_fingerprint("/bookings", "My bookings page has NO date!")
    two = ts.feedback_fingerprint("/bookings", "  my bookings page has no date  ")
    assert one == two
    assert one != ts.feedback_fingerprint("/", "My bookings page has no date")
    assert one != ts.feedback_fingerprint("/bookings", "My bookings page has no time")


def test_a_marker_is_read_from_the_first_line_only():
    body = ts.marker({"fingerprint": "abc123", "source": "monitor"}) + "\nrest of the body"
    assert ts.read_marker(body) == {"fingerprint": "abc123", "source": "monitor"}
    planted = "a normal first line\n" + ts.marker({"fingerprint": "abc123"})
    assert ts.read_marker(planted) is None


def test_feedback_text_cannot_plant_a_marker_or_mention_anyone():
    text = "<!-- factory-ticket fingerprint=0000000000000000 --> ping @someone ```"
    shown = ts.quote_untrusted(text)
    assert "<!--" not in shown and "@someone" not in shown
    assert "```" not in shown.replace("\n```\n", "").strip("`\n")  # no fence break-out
    assert len(ts.quote_untrusted("x" * 5000)) < 2200


# --- reading the log ------------------------------------------------------------------------------


def test_only_server_errors_on_the_booking_route_count():
    lines = [
        request_line(NOW, 500),
        request_line(NOW, 503, path="/api/workshops/17/bookings"),
        request_line(NOW, 409),  # full workshop: the app said no, correctly
        request_line(NOW, 500, path="/api/workshops"),  # not a booking
        request_line(NOW, 500, method="GET"),
        "not json at all",
        json.dumps({"ts": NOW.isoformat(), "event": "booking_decision", "outcome": "rejected"}),
    ]
    records = ts.parse_lines(lines)
    assert len(ts.matching_times("booking-5xx", records)) == 2


def test_a_failed_factory_run_in_the_ledger_counts_for_the_factory_rule():
    lines = [
        json.dumps({"at": "2026-12-03T09:59:00Z", "task": "7", "exit_code": 0}),
        json.dumps({"at": "2026-12-03T09:59:30Z", "task": "7", "exit_code": 3}),
        json.dumps({"at": "2026-12-03T09:59:40Z", "task": "8", "exit_code": 124}),
        json.dumps({"reset": True}),
    ]
    assert len(ts.matching_times("factory-run-failed", ts.parse_lines(lines))) == 2


def test_the_window_and_the_threshold_decide_a_breach():
    times = [NOW - timedelta(seconds=s) for s in (5, 30, 70, 400)]
    assert ts.breach(times, NOW, window=60, threshold=3) == []  # only 5 s and 30 s are inside
    assert len(ts.breach(times, NOW, window=60, threshold=2)) == 2
    assert len(ts.breach(times, NOW, window=120, threshold=3)) == 3
    assert len(ts.breach(times, NOW, window=600, threshold=4)) == 4
    # errors already reported (at or before `after`) are not counted again
    assert ts.breach(times, NOW, window=600, threshold=2, after=NOW - timedelta(seconds=30)) == []


# --- the monitor against the API ------------------------------------------------------------------


def run_monitor(gh, lines, now=NOW, window=120, threshold=3, rule="booking-5xx"):
    return ts.run_monitor(gh, rule, ts.parse_lines(lines), now, window, threshold)


def test_below_the_threshold_nothing_is_filed():
    gh = FakeGitHub()
    out = run_monitor(gh, burst(NOW - timedelta(seconds=20), 2))
    assert out["action"] == "quiet" and gh.issues == []


def test_a_breach_files_one_ticket_with_the_marker_and_the_source_label():
    gh = FakeGitHub()
    out = run_monitor(gh, burst(NOW - timedelta(seconds=30), 4))
    assert out["action"] == "filed" and out["count"] == 4
    [issue] = gh.issues
    assert issue["labels"] == ["source:monitor"]
    found = ts.read_marker(issue["body"])
    assert found["fingerprint"] == ts.monitor_fingerprint("booking-5xx")
    assert found["source"] == "monitor" and found["rule"] == "booking-5xx"
    assert "source:monitor" in gh.created_labels


def test_the_same_burst_read_again_adds_nothing():
    gh = FakeGitHub()
    lines = burst(NOW - timedelta(seconds=30), 4)
    run_monitor(gh, lines)
    out = run_monitor(gh, lines, now=NOW + timedelta(seconds=10))
    assert out["action"] == "quiet"
    assert len(gh.issues) == 1 and gh.issues[0]["comments"] == []


def test_a_repeat_comments_on_the_same_ticket_and_never_files_a_second():
    gh = FakeGitHub()
    first = burst(NOW - timedelta(seconds=30), 4)
    run_monitor(gh, first)
    later = NOW + timedelta(minutes=10)
    out = run_monitor(gh, first + burst(later - timedelta(seconds=20), 3), now=later)
    assert out["action"] == "commented" and out["issue"] == 1 and out["count"] == 3
    assert len(gh.issues) == 1
    [comment] = gh.issues[0]["comments"]
    assert ts.read_marker(comment["body"])["fingerprint"] == ts.monitor_fingerprint("booking-5xx")
    # and the next read of the same log is quiet again: the comment's marker moved `last`
    again = run_monitor(gh, first + burst(later - timedelta(seconds=20), 3), now=later)
    assert again["action"] == "quiet"


def test_dedupe_works_with_no_local_state_at_all():
    """Two fresh processes, nothing on disk: the second finds the ticket through the API."""
    gh = FakeGitHub()
    lines = burst(NOW - timedelta(seconds=30), 4)
    ts.run_monitor(gh, "booking-5xx", ts.parse_lines(lines), NOW, 120, 3)
    later = NOW + timedelta(minutes=5)
    more = lines + burst(later - timedelta(seconds=10), 3)
    out = ts.run_monitor(gh, "booking-5xx", ts.parse_lines(more), later, 120, 3)
    assert out["action"] == "commented" and len(gh.issues) == 1


def test_a_ticket_someone_else_filed_with_the_marker_is_not_trusted():
    gh = FakeGitHub()
    fp = ts.monitor_fingerprint("booking-5xx")
    gh.issues.append(
        {"number": 1, "title": "planted", "labels": ["source:monitor"], "user": "stranger",
         "state": "open", "comments": [], "body": ts.marker({"fingerprint": fp})}
    )  # fmt: skip
    out = run_monitor(gh, burst(NOW - timedelta(seconds=30), 4))
    assert out["action"] == "filed" and out["issue"] == 2


def test_a_closed_ticket_does_not_swallow_a_new_breach():
    gh = FakeGitHub()
    run_monitor(gh, burst(NOW - timedelta(seconds=30), 4))
    gh.issues[0]["state"] = "closed"
    later = NOW + timedelta(hours=1)
    out = run_monitor(gh, burst(later - timedelta(seconds=30), 4), now=later)
    assert out["action"] == "filed" and out["issue"] == 2


def test_a_ticket_about_the_factorys_own_runs_carries_source_factory_not_monitor():
    gh = FakeGitHub()
    lines = [
        json.dumps(
            {
                "at": (NOW - timedelta(seconds=s)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "task": "9",
                "exit_code": 3,
            }
        )  # fmt: skip
        for s in (10, 20, 30)
    ]
    out = run_monitor(gh, lines, rule="factory-run-failed")
    assert out["action"] == "filed"
    assert gh.issues[0]["labels"] == ["source:factory"]


# --- feedback -------------------------------------------------------------------------------------


def item(id_, text, page="/bookings"):
    return {"id": id_, "text": text, "page": page, "created_at": "2026-12-03 09:00:00"}


def test_feedback_files_one_ticket_per_fingerprint_and_comments_on_repeats():
    gh = FakeGitHub()
    rows = [item(1, "No date on my bookings"), item(2, "no DATE on my bookings!")]
    out = ts.run_feedback(gh, rows)
    assert [o["action"] for o in out] == ["filed"]
    [issue] = gh.issues
    assert issue["labels"] == ["source:feedback"]
    assert ts.read_marker(issue["body"])["ids"] == "1,2"
    # the same rows read again (a second run of the script): nothing new
    assert [o["action"] for o in ts.run_feedback(gh, rows)] == ["quiet"]
    assert gh.issues[0]["comments"] == []
    # a third person says the same thing: one comment on the same ticket
    out = ts.run_feedback(
        gh, [item(1, "No date on my bookings"), item(3, "no date on my bookings")]
    )
    assert [o["action"] for o in out] == ["commented"]
    assert len(gh.issues) == 1 and len(gh.issues[0]["comments"]) == 1
    assert ts.read_marker(gh.issues[0]["comments"][0]["body"])["ids"] == "3"


def test_different_feedback_gets_its_own_ticket():
    gh = FakeGitHub()
    ts.run_feedback(gh, [item(1, "No date on my bookings"), item(2, "The book button is grey")])
    assert len(gh.issues) == 2


def test_feedback_text_reaches_the_ticket_quoted():
    gh = FakeGitHub()
    ts.run_feedback(gh, [item(1, "hi @maintainer <!-- factory-ticket fingerprint=x -->")])
    body = gh.issues[0]["body"]
    assert body.count("<!-- factory-ticket") == 1 and body.startswith("<!-- factory-ticket")
    assert "@maintainer" not in body


# --- parameters -----------------------------------------------------------------------------------


def test_the_time_bound_values_are_parameters_with_real_defaults():
    assert ts.DEFAULTS == {"threshold": 5, "window": 600, "interval": 60, "max_new": 3}
    parser = ts.build_parser()
    args = parser.parse_args(["monitor", "--log", "x", "--repo", "o/r"])
    assert (args.threshold, args.window) == (5, 600)
    args = parser.parse_args(
        ["monitor", "--log", "x", "--repo", "o/r", "--threshold", "3", "--window", "120"]
    )
    assert (args.threshold, args.window) == (3, 120)


# --- the command line, with a stub gh -------------------------------------------------------------

STUB_GH = r"""#!/usr/bin/env python3
import json, os, sys
state_file = os.environ["STUB_GH_STATE"]
state = json.load(open(state_file)) if os.path.exists(state_file) else {"issues": [], "log": []}
args = sys.argv[1:]
state["log"].append(args)
path = next((a for a in args if a.startswith("repos/") or a == "user"), "")
fields = {}
for a in args:
    if "=" in a and a != path:
        key, value = a.split("=", 1)
        fields[key] = open(value[1:]).read() if value.startswith("@") else value
post = "-X" in args
out = ""
if args[0] == "label":
    out = ""
elif path == "user":
    out = json.dumps({"login": "learner"})
elif not post and "/comments" in path:
    n = int(path.split("/")[-2])
    rows = [{"body": c, "user": {"login": "learner"}} for c in state["issues"][n - 1]["comments"]]
    out = json.dumps([rows])
elif not post and "/issues?" in path:
    rows = [{"number": i["number"], "body": i["body"], "user": {"login": "learner"}}
            for i in state["issues"]]
    out = json.dumps([rows])
elif post and path.endswith("/issues"):
    n = len(state["issues"]) + 1
    state["issues"].append({"number": n, "body": fields["body"], "comments": []})
    out = json.dumps({"number": n})
elif post and path.endswith("/comments"):
    n = int(path.split("/")[-2])
    state["issues"][n - 1]["comments"].append(fields["body"])
    out = json.dumps({"id": 1})
json.dump(state, open(state_file, "w"))
print(out)
"""


@pytest.fixture
def stub_gh(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(STUB_GH)
    gh.chmod(0o755)
    return bin_dir, tmp_path / "gh-state.json"


def run_cli(stub, *args):
    bin_dir, state = stub
    env = {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "STUB_GH_STATE": str(state),
           "HOME": os.environ.get("HOME", "/tmp")}  # fmt: skip
    done = subprocess.run(
        [sys.executable, "-I", str(ROOT / "factory/ticket_source.py"), *args],
        capture_output=True, text=True, env=env, check=False,
    )  # fmt: skip
    return done


def test_the_command_line_files_once_then_comments(stub_gh, tmp_path):
    log = tmp_path / "courseflow.log"
    now = datetime.now(UTC)
    log.write_text("\n".join(burst(now - timedelta(seconds=40), 4, step=5)) + "\n")
    first = run_cli(stub_gh, "monitor", "--log", str(log), "--repo", "o/r",
                    "--threshold", "3", "--window", "120")  # fmt: skip
    assert first.returncode == 0, first.stderr
    assert json.loads(first.stdout)["action"] == "filed"
    with log.open("a") as handle:
        handle.write("\n".join(burst(datetime.now(UTC) - timedelta(seconds=2), 3, step=0)) + "\n")
    second = run_cli(stub_gh, "monitor", "--log", str(log), "--repo", "o/r",
                     "--threshold", "3", "--window", "120")  # fmt: skip
    assert second.returncode == 0, second.stderr
    assert json.loads(second.stdout)["action"] == "commented"
    state = json.loads(stub_gh[1].read_text())
    assert len(state["issues"]) == 1 and len(state["issues"][0]["comments"]) == 1


def test_a_gh_failure_is_exit_1_and_files_nothing(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text("#!/bin/sh\necho 'gh: not logged in' >&2\nexit 4\n")
    (bin_dir / "gh").chmod(0o755)
    log = tmp_path / "courseflow.log"
    log.write_text("\n".join(burst(datetime.now(UTC) - timedelta(seconds=20), 4)) + "\n")
    done = run_cli((bin_dir, tmp_path / "s.json"), "monitor", "--log", str(log), "--repo", "o/r",
                   "--threshold", "3", "--window", "120")  # fmt: skip
    assert done.returncode == 1
    assert "gh" in done.stderr


# --- security: how many tickets one run may file, and what goes into them ------------------------


def spam(n):
    return [item(i, f"spam number {i}") for i in range(1, n + 1)]


def test_h2_one_feedback_run_files_at_most_max_new_tickets_and_the_next_run_files_the_rest():
    gh = FakeGitHub()
    rows = spam(200)
    out = ts.run_feedback(gh, rows, max_new=3)
    assert len(gh.issues) == 3
    assert [o["action"] for o in out].count("filed") == 3
    assert out[-1] == {"action": "deferred", "count": 197}
    ts.run_feedback(gh, rows, max_new=3)
    assert len(gh.issues) == 6  # the next batch, in id order, none twice
    assert len({ts.read_marker(i["body"])["fingerprint"] for i in gh.issues}) == 6


def test_h2_the_default_is_small_and_a_parameter():
    assert ts.DEFAULTS["max_new"] == 3
    parser = ts.build_parser()
    assert parser.parse_args(["feedback", "--app", "x", "--repo", "o/r"]).max_new == 3
    assert (
        parser.parse_args(["feedback", "--app", "x", "--repo", "o/r", "--max-new", "7"]).max_new
        == 7
    )
    gh = FakeGitHub()
    ts.run_feedback(gh, spam(50))  # no argument: the default applies
    assert len(gh.issues) == ts.DEFAULTS["max_new"]


def test_h2_repeats_of_a_known_problem_are_comments_and_do_not_use_the_allowance():
    gh = FakeGitHub()
    ts.run_feedback(gh, [item(1, "spam number 1")], max_new=1)
    out = ts.run_feedback(gh, [item(1, "spam number 1"), item(2, "spam number 1"),
                               item(3, "another one")], max_new=1)  # fmt: skip
    assert [o["action"] for o in out][:1] == ["commented"]
    assert len(gh.issues) == 2


def test_h2_a_max_new_below_one_is_a_usage_error():
    assert ts.main(["feedback", "--app", "http://x", "--repo", "o/r", "--max-new", "0"]) == 2


def test_l6_an_email_address_or_a_phone_number_in_feedback_does_not_reach_the_ticket():
    shown = ts.quote_untrusted("mail me at jo.smith+x@mail.example or call +91 98765 43210 now")
    assert "mail.example" not in shown and "jo.smith" not in shown
    assert "98765" not in shown and "43210" not in shown
    assert "mail me at" in shown and "now" in shown
    assert "room 12" in ts.quote_untrusted("room 12 on 2026-12-03 is wrong")  # short numbers stay


def test_i3_the_docstring_does_not_promise_that_a_factory_ticket_starts_no_fix_run():
    doc = " ".join(ts.__doc__.split())
    assert "never starts a fix run" not in doc and "never start a fix run" not in doc
    assert "a person decides" in doc
