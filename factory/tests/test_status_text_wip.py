"""status_text.py, Module 8: the ticket message when the review queue is full, and the pull request
message that says a review was requested."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import status_text  # noqa: E402

RUN = "https://example.test/run/1"


def test_wip_limit_says_why_nothing_started_and_what_to_do():
    text = status_text.compose("wip_limit", RUN, reason="4 open factory pull requests, limit 3")
    assert text.startswith("**Not started")
    assert "4 open factory pull requests, limit 3" in text
    assert "no pull request was opened" in text.lower()
    assert "factory:build" in text and RUN in text


def test_wip_limit_reason_cannot_become_markup():
    text = status_text.compose("wip_limit", RUN, reason="a\n# heading")
    assert "\n# heading" not in text


def test_the_opened_message_says_a_review_was_requested():
    text = status_text.compose("pr_opened", RUN, pr_url="https://x/pr/1")
    assert "review" in text.lower() and "https://x/pr/1" in text
