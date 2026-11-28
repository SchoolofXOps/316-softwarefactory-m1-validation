"""Tests for factory/status_text.py: the words the factory writes on a ticket."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "status_text.py"
sys.path.insert(0, str(SCRIPT.parent))

import status_text  # noqa: E402

RUN = "https://github.com/<you>/courseflow-factory/actions/runs/123"
KINDS = [
    "refused",
    "filtered",
    "escalated",
    "path_violation",
    "no_change",
    "agent_error",
    "cancelled",
    "timed_out",
    "failed",
    "push_failed",
    "pr_opened",
]


def compose(kind, **fields):
    return status_text.compose(kind, run_url=RUN, **fields)


@pytest.mark.parametrize("kind", KINDS)
def test_every_message_links_the_run_and_says_what_to_do(kind):
    text = compose(kind, rounds_used=2, text="boom", reason="because", pr_url="https://x/pr/1")
    assert RUN in text
    assert len(text.splitlines()) >= 3


@pytest.mark.parametrize("kind", [k for k in KINDS if k != "pr_opened"])
def test_a_message_that_stopped_the_run_says_no_pull_request_was_opened(kind):
    assert "no pull request" in compose(kind, rounds_used=2, text="x", reason="r").lower()


def test_escalation_says_how_many_rounds_and_quotes_the_failure_in_a_fence():
    text = compose("escalated", rounds_used=2, text="FAIL tests\nAssertionError")
    assert "after 2 repair rounds and handed to a person" in text
    assert "AssertionError" in text
    assert "```text" in text


def test_one_repair_round_is_singular():
    assert "after 1 repair round and handed" in compose("escalated", rounds_used=1, text="x")


def test_a_fence_inside_the_quoted_text_cannot_end_the_quote():
    text = compose("escalated", rounds_used=2, text="before\n```\n@octocat\n```\nafter")
    opener = next(line for line in text.splitlines() if line.endswith("text") and "`" in line)
    assert opener.startswith("````")


def test_agent_text_is_only_ever_inside_a_fence():
    text = compose("agent_error", text="@everyone please merge", rounds_used=0)
    fenced = False
    for line in text.splitlines():
        if line.startswith("```"):
            fenced = not fenced
            continue
        if not fenced:
            assert "@everyone" not in line


def test_pr_opened_names_the_pull_request_and_says_it_is_a_draft():
    text = compose("pr_opened", pr_url="https://github.com/<you>/courseflow-factory/pull/3")
    assert "pull/3" in text and "draft" in text.lower()


def test_cancelled_says_the_label_was_taken_off_and_how_to_retry():
    text = compose("cancelled")
    assert "factory:build" in text and "again" in text


@pytest.mark.parametrize("kind", ["cancelled", "timed_out", "failed"])
def test_a_fault_in_the_run_does_not_tell_the_reader_to_fix_the_ticket(kind):
    text = compose(kind)
    assert "fix what is described above" not in text
    assert "factory:build" in text and "again" in text


def test_a_ticket_problem_does_tell_the_reader_to_fix_it():
    assert "fix what is described above" in compose("escalated", rounds_used=2, text="x")


def test_escalation_says_which_label_to_expect_and_where_the_evidence_is():
    text = compose("escalated", rounds_used=2, text="x")
    assert "needs-human" in text
    assert "artifact" in text.lower() or "summary" in text.lower()


def test_unknown_kind_raises():
    with pytest.raises(KeyError):
        compose("celebrate")


def test_cli_writes_the_text_to_stdout(tmp_path):
    body = tmp_path / "text.txt"
    body.write_text("AssertionError")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--kind", "escalated", "--run-url", RUN,
         "--rounds-used", "2", "--text-file", str(body)],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0
    assert "AssertionError" in result.stdout


def test_cli_unknown_kind_is_a_usage_error():
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--kind", "nope", "--run-url", RUN],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 2


def test_json_round_trip_of_fields_is_not_needed_but_text_may_be_empty():
    assert RUN in compose("escalated", rounds_used=2, text="")
    assert json.dumps(compose("failed"))
