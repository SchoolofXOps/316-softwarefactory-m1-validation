"""Tests for factory/authorise.py: who may start a build, and for which tickets."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "authorise.py"
sys.path.insert(0, str(SCRIPT.parent))

import authorise  # noqa: E402


def decide(role, *labels):
    return authorise.decide(role, list(labels))


@pytest.mark.parametrize("role", ["write", "maintain", "admin"])
def test_a_writer_may_build_a_ticket_that_passed_admission(role):
    assert decide(role, "factory:ready")["allowed"] is True


@pytest.mark.parametrize("role", ["read", "triage", "none", "", None])
def test_nobody_below_write_may_build_anything(role):
    assert decide(role, "factory:ready")["allowed"] is False
    assert decide(role, "needs-human")["allowed"] is False


def test_a_ticket_held_for_a_human_needs_a_maintainer_to_override():
    assert decide("maintain", "needs-human")["allowed"] is True
    assert decide("admin", "needs-human")["allowed"] is True
    # A writer may build admitted tickets but may not overrule the hold.
    refused = decide("write", "needs-human")
    assert refused["allowed"] is False
    assert "maintainer" in refused["reason"]


def test_a_hold_wins_over_a_ready_label():
    # Admission removes one when it adds the other, but a stale pair must not slip through.
    assert decide("write", "factory:ready", "needs-human")["allowed"] is False
    assert decide("maintain", "factory:ready", "needs-human")["allowed"] is True


def test_a_ticket_with_neither_label_has_not_been_admitted():
    refused = decide("admin", "bug")
    assert refused["allowed"] is False
    assert "admission" in refused["reason"]


def test_unrelated_labels_do_not_matter():
    assert decide("write", "bug", "factory:ready", "factory:build")["allowed"] is True


def test_label_comparison_is_exact():
    assert decide("admin", "factory:ready-ish")["allowed"] is False
    assert decide("admin", "Factory:Ready")["allowed"] is False


def test_the_reason_names_the_rule_that_decided():
    assert decide("write", "factory:ready")["rule"] == "writer-and-admitted"
    assert decide("maintain", "needs-human")["rule"] == "maintainer-override"
    assert decide("read", "factory:ready")["rule"] == "actor-cannot-write"


def run_cli(*args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], capture_output=True, text=True, check=False
    )


def test_cli_exit_code_and_json():
    ok = run_cli("--role", "write", "--labels-json", '["factory:ready"]')
    assert ok.returncode == 0
    assert json.loads(ok.stdout)["allowed"] is True
    no = run_cli("--role", "read", "--labels-json", '["factory:ready"]')
    assert no.returncode == 1
    assert json.loads(no.stdout)["allowed"] is False


def test_cli_refuses_when_the_role_is_missing_rather_than_guessing():
    result = run_cli("--role", "", "--labels-json", '["factory:ready"]')
    assert result.returncode == 1


def test_cli_bad_labels_is_a_usage_error():
    result = run_cli("--role", "write", "--labels-json", "not json")
    assert result.returncode == 2


# --- Module 14 security review H1: who may say which hidden category must run ------------------


def issue(labels, events):
    return {"labels": labels, "events": events}


def ev(label, actor):
    return {"label": label, "actor": actor}


def test_a_holdout_label_applied_by_a_writer_is_expected():
    got = authorise.expected_categories(
        [issue(["holdout:feature", "bug"], [ev("holdout:feature", "alice")])], {"alice": "write"}
    )
    assert got == ["feature"]


def test_a_holdout_label_applied_by_someone_without_write_is_ignored():
    got = authorise.expected_categories(
        [issue(["holdout:feature"], [ev("holdout:feature", "mallory")])], {"mallory": "triage"}
    )
    assert got == []


def test_a_holdout_label_whose_labeller_cannot_be_looked_up_is_ignored():
    got = authorise.expected_categories(
        [issue(["holdout:feature"], [ev("holdout:feature", "ghost")])], {}
    )
    assert got == []


def test_the_latest_labeller_counts():
    events = [ev("holdout:feature", "alice"), ev("holdout:feature", "mallory")]
    got = authorise.expected_categories(
        [issue(["holdout:feature"], events)], {"alice": "admin", "mallory": "read"}
    )
    assert got == []


def test_a_label_with_no_event_is_ignored():
    assert authorise.expected_categories([issue(["holdout:feature"], [])], {"a": "admin"}) == []


@pytest.mark.parametrize(
    "name",
    [
        "holdout:Feature",
        "holdout:",
        "holdout:a b",
        "holdout:" + "x" * 41,
        "holdout:a,b",
        "holdout:a/b",
    ],
)
def test_a_label_that_is_not_a_plain_category_name_is_ignored(name):
    got = authorise.expected_categories([issue([name], [ev(name, "alice")])], {"alice": "admin"})
    assert got == []


def test_categories_from_several_tickets_are_joined_sorted_and_unique():
    a = issue(
        ["holdout:zeta", "holdout:alpha"], [ev("holdout:zeta", "a"), ev("holdout:alpha", "a")]
    )
    b = issue(["holdout:alpha"], [ev("holdout:alpha", "a")])
    assert authorise.expected_categories([a, b], {"a": "maintain"}) == ["alpha", "zeta"]


def test_a_label_that_was_removed_is_not_expected():
    assert authorise.expected_categories(
        [issue(["bug"], [ev("holdout:feature", "alice")])], {"alice": "admin"}
    ) == []
