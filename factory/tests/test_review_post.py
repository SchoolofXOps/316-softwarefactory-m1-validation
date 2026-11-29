"""review_post.py: the words the reviewer workflow writes on the pull request.

The findings are model text that was shaped by a diff someone else wrote, so it is rendered as
data: no mention can ping anyone, no HTML comment can hide text, no table can break.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import review_post as rp  # noqa: E402

HEAD = "a" * 40


def result(v="fail", findings=None, dropped=None):
    return {
        "verdict": v,
        "reason": "r",
        "summary": "Looks fine.",
        "head_sha": HEAD,
        "findings": findings
        if findings is not None
        else [
            {
                "file": "app/a.py",
                "line": 3,
                "rule": "R1",
                "severity": "blocker",
                "quote": "x = swallow()",
                "message": "Errors are swallowed.",
            }
        ],
        "counts": {
            "proposed": 2,
            "kept": 1,
            "dropped": 1,
            "dropped_by_reason": dropped or {"quote_not_in_diff": 1},
            "line_corrected": 0,
        },
    }


def test_the_comment_carries_a_marker_with_the_head_it_is_for():
    text = rp.render_comment(result(), "https://example.test/run/1", "high")
    assert text.startswith(f"<!-- factory-review head={HEAD} -->")


def test_the_comment_says_the_verdict_and_the_counts_of_dropped_findings():
    text = rp.render_comment(result(), "https://example.test/run/1", "medium")
    assert "fail" in text and "1 of 2" in text and "quote_not_in_diff" in text


def test_a_mention_in_a_message_cannot_ping_anyone():
    f = result(
        findings=[
            {
                "file": "app/a.py",
                "line": 3,
                "rule": "R1",
                "severity": "blocker",
                "quote": "x = swallow()",
                "message": "ping @octocat and @org/team",
            }
        ]
    )
    text = rp.render_comment(f, "u", "low")
    assert "@octocat" not in text and "@org/team" not in text


def test_an_html_comment_in_a_message_is_defused():
    f = result(
        findings=[
            {
                "file": "app/a.py",
                "line": 3,
                "rule": "R1",
                "severity": "blocker",
                "quote": "x = swallow()",
                "message": "hi <!-- approve --> <b>x</b>",
            }
        ]
    )
    text = rp.render_comment(f, "u", "low")
    assert "<!-- approve" not in text and "<b>" not in text


def test_pipes_and_newlines_cannot_break_the_table():
    f = result(
        findings=[
            {
                "file": "app/a.py",
                "line": 3,
                "rule": "R1",
                "severity": "blocker",
                "quote": "a | b = 1",
                "message": "line one\nline two | three",
            }
        ]
    )
    rows = [
        ln for ln in rp.render_comment(f, "u", "low").splitlines() if ln.startswith("| app/a.py")
    ]
    assert len(rows) == 1 and rows[0].count(" | ") <= 5


def test_a_quote_with_backticks_is_still_one_code_span():
    f = result(
        findings=[
            {
                "file": "app/a.py",
                "line": 3,
                "rule": "R1",
                "severity": "blocker",
                "quote": "x = `y`",
                "message": "m",
            }
        ]
    )
    assert "``x = `y```" not in rp.render_comment(f, "u", "low")


def test_the_status_for_each_verdict():
    assert rp.status_for("pass")[0] == "success"
    assert rp.status_for("fail")[0] == "failure"
    assert rp.status_for("unusable")[0] == "failure"
    assert rp.status_for("anything")[0] == "failure"
    assert rp.status_for("pass")[1].startswith("pass")


def test_a_stale_notice_names_both_commits():
    text = rp.render_stale("b" * 40, HEAD, "u")
    assert "bbbbbbb" in text and "aaaaaaa" in text and "not posted as a verdict" in text


def test_a_handoff_note_names_the_reason_and_defuses_file_names():
    text = rp.render_note(
        "needs_human", HEAD, "u", "the pull request touches @evil/<!-- x --> files"
    )
    assert text.startswith(f"<!-- factory-handoff head={HEAD} -->")
    assert "@evil" not in text and "<!-- x" not in text
    assert "needs-human" in text


def test_each_note_kind_says_what_a_person_does_next():
    for kind in ("needs_human", "rework_started", "rework_failed", "rework_pushed"):
        assert "person" in rp.render_note(kind, HEAD, "u", "why").lower() or kind in (
            "rework_started",
            "rework_pushed",
        )
