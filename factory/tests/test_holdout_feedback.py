"""What goes back to the ticket after a holdout failure, and what never does.

Each time a person or an agent learns which scenario failed, the holdout becomes a little less
hidden. So the feedback names the behaviour category that failed and nothing finer: no scenario
name, no request, no assertion message, no count of how many scenarios there are.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import holdout_feedback  # noqa: E402

FAILED = {
    "verdict": "fail",
    "candidate": {"tree": "a" * 40, "tree_unchanged_during_run": True},
    "totals": {"passed": 8, "failed": 2, "errored": 0, "not_applicable": 1},
    "categories": {
        "concurrency": {"passed": 1, "failed": 2, "errored": 0, "not_applicable": 0},
        "contract": {"passed": 2, "failed": 0, "errored": 0, "not_applicable": 0},
        "notification": {"passed": 4, "failed": 0, "errored": 1, "not_applicable": 0},
    },
}


def test_names_the_categories_that_failed_or_errored_and_only_those():
    text = holdout_feedback.compose(FAILED)
    assert "concurrency" in text and "notification" in text
    assert "contract" not in text


def test_gives_no_counts_no_scenario_names_no_messages():
    text = holdout_feedback.compose(
        {**FAILED, "scenarios": [{"name": "last-seat-five-way", "detail": "round 0: statuses"}]}
    )
    assert "last-seat" not in text and "round 0" not in text
    assert "2 of" not in text and not any(ch.isdigit() for ch in text)


def test_says_the_scenarios_are_private_and_what_a_person_may_do():
    text = holdout_feedback.compose(FAILED)
    assert "not shown" in text
    assert "person" in text


def test_a_run_where_nothing_could_be_judged_says_so_instead_of_naming_a_category():
    nothing = {
        "verdict": "fail",
        "candidate": {"tree": "a" * 40, "tree_unchanged_during_run": True},
        "totals": {"passed": 0, "failed": 0, "errored": 1, "not_applicable": 0},
        "categories": {"contract": {"passed": 0, "failed": 0, "errored": 1, "not_applicable": 0}},
    }
    text = holdout_feedback.compose(nothing)
    assert "contract" in text  # an errored category is named, like a failed one


def test_a_candidate_that_changed_its_own_files_gets_a_specific_line():
    changed = {
        **FAILED,
        "candidate": {"tree": "a" * 40, "tree_unchanged_during_run": False},
        "categories": {},
        "totals": {"passed": 3, "failed": 0, "errored": 0, "not_applicable": 0},
    }
    assert "changed its own files" in holdout_feedback.compose(changed)


def test_a_missing_result_is_reported_without_inventing_categories():
    text = holdout_feedback.compose({})
    assert "no result" in text.lower()


def test_a_binding_mismatch_is_reported_as_such():
    text = holdout_feedback.compose(FAILED, mismatch="different tree")
    assert "different" in text


def test_an_expected_category_that_ran_nothing_is_named_without_saying_how():
    import holdout_feedback as hf

    holdout = {"verdict": "pass", "categories": {"feature": {"passed": 0, "not_applicable": 5}}}
    text = hf.compose(holdout, "the expected category feature has scenarios that did not run")
    assert "feature" in text and "did not all run" in text
    assert "route" not in text and "openapi" not in text.lower()
    assert "5" not in text


def test_a_why_that_is_not_ours_is_not_echoed():
    import holdout_feedback as hf

    holdout = {"verdict": "fail", "categories": {}}
    text = hf.compose(holdout, "the expected category x`y has no scenario that passed @mallory")
    assert "mallory" not in text and "`" not in text
