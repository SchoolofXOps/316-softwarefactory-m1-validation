"""Module 13 deep dive: the demotion floor, the sampling arithmetic and the cost of error vs the
cost of checking. Each tool calls the factory's own code where there is code to call."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import cost_model  # noqa: E402
import floor_lab  # noqa: E402
import sampling_math  # noqa: E402

# --- the floor -----------------------------------------------------------------------------------


def test_every_floor_scenario_gives_the_level_the_rules_promise():
    rows = {r["scenario"]: r["effective"] for r in floor_lab.scenarios()}
    assert rows == {
        "promoted, approved by a code owner": "merge",
        "the same grant after a revert inside the window": "repair",
        "a later status tries to clear the record": "observe",
        "the bot edits autonomy.yaml without a reviewed pull request": "repair",
        "a reviewed pull request writes a new grant": "merge",
        "a promotion that names someone who is not a code owner": "repair",
        "docs promoted to merge (not recognised from the change)": "repair",
    }


def test_the_floor_table_prints():
    out = subprocess.run([sys.executable, "-I", str(HERE / "floor_lab.py")], capture_output=True,
                         text=True, check=True).stdout  # fmt: skip
    assert out.splitlines()[0].startswith("scenario")
    assert "a reviewed pull request writes a new grant" in out


# --- sampling ------------------------------------------------------------------------------------


def test_a_bad_change_is_read_with_probability_one_in_n():
    assert sampling_math.p_bad_unread(k=1, p=1.0, n=5) == pytest.approx(0.8)
    assert sampling_math.p_bad_unread(k=10, p=0.1, n=1) == pytest.approx(0.0, abs=1e-12)


def test_expected_merges_until_a_bad_change_is_read():
    assert sampling_math.merges_until_seen(p=0.05, n=5) == pytest.approx(100)
    assert sampling_math.merges_until_seen(p=0.0, n=5) == float("inf")


def test_the_sampling_table_matches_the_factorys_own_rule():
    table = sampling_math.table(ns=(1, 2, 5), ps=(0.05,), k=20)
    assert [r["sampled_of_20"] for r in table] == [20, 10, 4]


# --- cost of error vs cost of checking ----------------------------------------------------------


RUNS = {
    "autonomous_merges": [
        {"pr": 1, "check_minutes": 6.0, "reverted_after_minutes": None},
        {"pr": 2, "check_minutes": 7.0, "reverted_after_minutes": 4.0},
    ]
}


def test_the_numbers_come_from_the_run_records():
    facts = cost_model.from_runs(RUNS)
    assert facts == {"merges": 2, "reverted": 1, "bad_rate": 0.5, "check_minutes": 6.5,
                     "minutes_to_revert": 4.0}  # fmt: skip


def test_autonomy_pays_when_the_expected_error_costs_less_than_the_review_it_saves():
    cheap = cost_model.compare(bad_rate=0.01, review_minutes=15, error_minutes=120, every=5)
    assert cheap["autonomy_per_change"] < cheap["review_per_change"]
    dear = cost_model.compare(bad_rate=0.5, review_minutes=15, error_minutes=120, every=5)
    assert dear["autonomy_per_change"] > dear["review_per_change"]
    assert cheap["break_even_bad_rate"] == pytest.approx(15 * (1 - 1 / 5) / 120)


def test_the_cost_model_reads_a_run_file(tmp_path):
    f = tmp_path / "runs.json"
    f.write_text(json.dumps(RUNS))
    out = subprocess.run([sys.executable, "-I", str(HERE / "cost_model.py"), "--runs", str(f),
                          "--review-minutes", "15", "--error-minutes", "120"],
                         capture_output=True, text=True, check=True).stdout  # fmt: skip
    assert "bad rate in these runs: 1 of 2" in out
    assert "break-even bad rate" in out
