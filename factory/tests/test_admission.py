"""Tests for factory/admission.py: the check that decides whether a ticket may be built.

Run from the root of your repository:  python -m pytest factory/tests/test_admission.py -q
(The path is given on purpose: pyproject.toml keeps the application tests in tests/.)
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

# admission.py lives one folder up; no package, so put that folder on the path.
FACTORY = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FACTORY))

from admission import check_ticket  # noqa: E402

CRITERIA = """\
1. Given workshop 3 has no bookings, when alice and bob book it at once, then one response is 201 \
and the other is 409.
2. Given alice already booked workshop 1, when alice books it again, then the response is 409 \
and she still has one booking.
- When a booking is refused, the system shall not write a booking_accepted audit row.
"""

SECTIONS = {
    "Problem and users": "Two learners can both get the last seat. Organizers handle it.",
    "Business rules": "1. A workshop never has more confirmed bookings than its capacity.",
    "Non-goals": "- No waiting list.\n- No change to API paths.",
    "Acceptance criteria": CRITERIA,
    "Files that may change": "app/bookings.py and new files under tests/",
    "Failure cases": "_No response_",
    "Depends on": "_No response_",
    "Risk tier": "medium: behaviour change behind existing tests",
}


def body(**overrides):
    """Build an issue body the way a GitHub issue form renders it."""
    sections = {**SECTIONS, **overrides}
    parts = []
    for label, text in sections.items():
        if text is None:  # leave the whole section out
            continue
        parts.append(f"### {label}\n\n{text}\n")
    return "\n".join(parts)


def test_good_ticket_is_admitted():
    r = check_ticket(body())
    assert r["admit"] is True
    assert r["risk_tier"] == "medium"
    assert r["missing"] == []
    assert r["reasons"] == []


def test_low_tier_good_ticket_is_admitted():
    r = check_ticket(body(**{"Risk tier": "low: docs, tests, internal refactor"}))
    assert r["admit"] is True
    assert r["risk_tier"] == "low"


def test_one_line_complaint_is_held_with_everything_missing():
    r = check_ticket("Sometimes two people get the last seat in a workshop. Please fix it.\n")
    assert r["admit"] is False
    assert r["risk_tier"] is None
    for name in (
        "Problem and users",
        "Business rules",
        "Non-goals",
        "Acceptance criteria",
        "Files that may change",
        "Risk tier",
    ):
        assert name in r["missing"]
    assert any("one-line" in reason or "no ticket sections" in reason for reason in r["reasons"])


@pytest.mark.parametrize("empty", ["", None, "   \n\n"])
def test_empty_body_is_held(empty):
    r = check_ticket(empty)
    assert r["admit"] is False
    assert "Acceptance criteria" in r["missing"]


@pytest.mark.parametrize(
    "section",
    [
        "Problem and users",
        "Business rules",
        "Non-goals",
        "Acceptance criteria",
        "Files that may change",
        "Risk tier",
    ],
)
def test_each_required_section_missing_is_named(section):
    r = check_ticket(body(**{section: None}))
    assert r["admit"] is False
    assert r["missing"] == [section]


@pytest.mark.parametrize("filler", ["_No response_", "", "TBD", "n/a", "none", "ok"])
def test_trivial_content_counts_as_missing(filler):
    r = check_ticket(body(**{"Non-goals": filler}))
    assert r["admit"] is False
    assert r["missing"] == ["Non-goals"]


def test_failure_cases_and_depends_on_are_optional():
    r = check_ticket(body(**{"Failure cases": None, "Depends on": None}))
    assert r["admit"] is True


def test_two_criteria_are_not_enough():
    two = "\n".join(CRITERIA.splitlines()[:2])
    r = check_ticket(body(**{"Acceptance criteria": two}))
    assert r["admit"] is False
    assert any("at least 3" in reason for reason in r["reasons"])


def test_criteria_that_are_not_checkable_are_named():
    vague = (
        "1. The booking system works correctly under load.\n"
        "2. Given alice booked, when she books again, then the response is 409.\n"
        "3. It should be fast and reliable.\n"
        "4. When two requests race, the system shall confirm exactly one.\n"
    )
    r = check_ticket(body(**{"Acceptance criteria": vague}))
    assert r["admit"] is False
    joined = " ".join(r["reasons"])
    assert "works correctly under load" in joined
    assert "fast and reliable" in joined
    assert "alice booked" not in joined  # the good ones are not blamed


def test_given_when_then_in_the_wrong_order_is_not_checkable():
    wrong = (
        "1. Then the response is 409, when alice books twice, given alice exists.\n"
        "2. Given a, when b, then c.\n"
        "3. Given d, when e, then f.\n"
    )
    r = check_ticket(body(**{"Acceptance criteria": wrong}))
    assert r["admit"] is False
    assert any("Then the response is 409" in reason for reason in r["reasons"])


def test_ears_without_shall_is_not_checkable():
    r = check_ticket(
        body(
            **{
                "Acceptance criteria": "- When x happens, the system will do y.\n"
                "- Given a, when b, then c.\n- Given d, when e, then f.\n"
            }
        )
    )
    assert r["admit"] is False


def test_criteria_continuation_lines_and_headings_are_handled():
    text = (
        "**Given-When-Then examples**\n\n"
        "1. Given workshop 3 has no bookings,\n   when alice and bob book at once,\n"
        "   then one is 201 and one is 409.\n"
        "2. Given a, when b, then c.\n\n"
        "**EARS statements**\n\n"
        "- When two requests race, the system shall confirm exactly one.\n"
    )
    r = check_ticket(body(**{"Acceptance criteria": text}))
    assert r["admit"] is True, r


def test_checkbox_list_items_are_accepted():
    text = (
        "- [ ] Given a, when b, then c.\n- [ ] Given d, when e, then f.\n"
        "- [x] The system shall do something specific.\n"
    )
    assert check_ticket(body(**{"Acceptance criteria": text}))["admit"] is True


def test_high_tier_is_never_admitted_even_when_perfect():
    r = check_ticket(body(**{"Risk tier": "high: data, money, auth or concurrency"}))
    assert r["admit"] is False
    assert r["risk_tier"] == "high"
    assert r["missing"] == []
    assert any("high" in reason and "human" in reason for reason in r["reasons"])


def test_tier_is_read_case_insensitively():
    r = check_ticket(body(**{"Risk tier": "  High"}))
    assert r["risk_tier"] == "high"
    assert r["admit"] is False


def test_unknown_tier_counts_as_not_chosen():
    r = check_ticket(body(**{"Risk tier": "somewhat risky"}))
    assert r["admit"] is False
    assert r["risk_tier"] is None
    assert "Risk tier" in r["missing"]


def test_crlf_line_endings():
    r = check_ticket(body().replace("\n", "\r\n"))
    assert r["admit"] is True, r


def test_extra_blank_lines_and_trailing_spaces():
    ugly = body().replace("\n\n", "\n\n\n\n").replace("### ", "###  ").replace("\n", "  \n")
    r = check_ticket(ugly)
    assert r["admit"] is True, r


def test_heading_lookalike_inside_a_section_does_not_split_it():
    # A level-4 heading or "###" in the middle of a line is content, not a new section.
    text = CRITERIA + "\n#### Notes\nsee issue #3 and ### not a heading\n"
    r = check_ticket(body(**{"Acceptance criteria": text}))
    assert r["missing"] == []
    assert r["admit"] is True  # the extra lines are read as wrapped text of the last criterion


def test_labels_match_without_regard_to_case():
    b = body().replace("### Non-goals", "### NON-GOALS")
    assert check_ticket(b)["admit"] is True


def test_result_keys():
    assert set(check_ticket(body())) == {"admit", "risk_tier", "missing", "reasons"}


# --- the command line ---------------------------------------------------------------------------


def run_cli(*args):
    return subprocess.run(
        [sys.executable, str(FACTORY / "admission.py"), *args],
        capture_output=True,
        text=True,
    )


def test_cli_admit_exits_0_and_prints_json(tmp_path):
    f = tmp_path / "body.md"
    f.write_text(body())
    p = run_cli("--body-file", str(f))
    assert p.returncode == 0
    assert json.loads(p.stdout)["admit"] is True


def test_cli_hold_exits_1(tmp_path):
    f = tmp_path / "body.md"
    f.write_text("Please fix it.")
    p = run_cli("--body-file", str(f))
    assert p.returncode == 1
    assert json.loads(p.stdout)["admit"] is False


def test_cli_high_tier_exits_1(tmp_path):
    f = tmp_path / "body.md"
    f.write_text(body(**{"Risk tier": "high: concurrency"}))
    assert run_cli("--body-file", str(f)).returncode == 1


def test_cli_usage_errors_exit_2(tmp_path):
    assert run_cli().returncode == 2
    assert run_cli("--body-file", str(tmp_path / "missing.md")).returncode == 2
    assert run_cli("--nope").returncode == 2


def test_cli_reads_crlf_file_bytes(tmp_path):
    f = tmp_path / "body.md"
    f.write_bytes(body().replace("\n", "\r\n").encode())
    assert run_cli("--body-file", str(f)).returncode == 0


# One meaningful item is enough for the lists where one item is a normal answer.
@pytest.mark.parametrize("files", ["README.md", "Dockerfile", "app/bookings.py, tests/"])
def test_one_file_is_enough_for_files_that_may_change(files):
    r = check_ticket(body(**{"Files that may change": files}))
    assert r["admit"] is True
    assert r["missing"] == []


def test_one_non_goal_is_enough():
    r = check_ticket(body(**{"Non-goals": "Waitlist"}))
    assert r["admit"] is True


@pytest.mark.parametrize("section", ["Files that may change", "Non-goals"])
def test_no_response_placeholder_still_counts_as_empty(section):
    r = check_ticket(body(**{section: "_No response_"}))
    assert r["admit"] is False
    assert r["missing"] == [section]


@pytest.mark.parametrize("section", ["Problem and users", "Business rules"])
def test_problem_and_rules_keep_the_stricter_rule(section):
    r = check_ticket(body(**{section: "Broken"}))
    assert r["admit"] is False
    assert r["missing"] == [section]


SPEC_FILE = (
    "# Spec: the last seat\n\n## Problem and users\n\nTwo learners book the last seat.\n\n"
    "## Business rules\n\n1. Never oversell.\n"
)
POINTER = (
    "# Fix the last-seat bug\n\n"
    "Implement the spec in `specs/last-seat.md`. Read it first and follow it.\n"
)


@pytest.mark.parametrize("text", [SPEC_FILE, POINTER])
def test_spec_or_pointer_file_is_told_to_use_the_form(text):
    r = check_ticket(text)
    assert r["admit"] is False
    joined = " ".join(r["reasons"])
    assert "no form sections found" in joined
    assert "### headings" in joined
    assert "one-line" not in joined


def test_one_line_request_keeps_the_one_line_wording():
    r = check_ticket("Sometimes two people get the last seat in a workshop. Please fix it.\n")
    joined = " ".join(r["reasons"])
    assert "one-line request" in joined
    assert "no form sections found" not in joined
