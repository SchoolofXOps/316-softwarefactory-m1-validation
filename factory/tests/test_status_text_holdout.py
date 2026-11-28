import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import status_text  # noqa: E402

RUN = "https://example.invalid/run/1"


def test_holdout_failed_says_no_pull_request_no_repair_and_puts_the_feedback_in_a_fence():
    text = status_text.compose(
        "holdout_failed", RUN, text="Behaviour that did not hold: concurrency."
    )
    assert "No pull request was opened" in text
    assert "no repair round" in text
    assert "```text\nBehaviour that did not hold: concurrency.\n```" in text
    assert "needs-human" in text and RUN in text


def test_holdout_feedback_cannot_become_markup_on_the_ticket():
    text = status_text.compose("holdout_failed", RUN, text="```\n@someone [x](http://e)")
    assert text.count("````") >= 2  # the fence is longer than any run of backticks inside


def test_gate_unavailable_is_a_fault_in_the_run_and_names_the_job():
    text = status_text.compose("gate_unavailable", RUN)
    assert "evaluate" in text and "fault in the run" in text
    assert "No pull request was opened" in text
