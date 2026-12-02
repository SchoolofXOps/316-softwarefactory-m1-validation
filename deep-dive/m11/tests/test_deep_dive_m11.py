"""Module 11 deep dive: the harness comparison and the counter-metric check."""

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import counter_metrics  # noqa: E402
import harness_compare  # noqa: E402


def ledger(path, *rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


def line(task, ok=True, model="made-up-model-1", tokens=1000):
    return {
        "task": task,
        "exit_code": 0 if ok else 1,
        "is_error": not ok,
        "model": model,
        "tokens": {"total": tokens},
        "turns": 5,
    }


def test_compare_pairs_tasks_and_counts_what_changed(tmp_path):
    a = ledger(tmp_path / "a", line("1", False), line("2"), line("3", False), line("9"))
    b = ledger(tmp_path / "b", line("1"), line("2"), line("3"), {"reset": True})
    result = harness_compare.compare(harness_compare.records(a), harness_compare.records(b))
    assert result["tasks"] == 3
    assert (result["fixed_by_the_change"], result["broken_by_the_change"]) == (2, 0)
    assert result["sign_test_p"] == 0.5  # two of two is not evidence


def test_compare_refuses_when_the_model_changed_and_never_prints_it(tmp_path):
    a = ledger(tmp_path / "a", line("1"))
    b = ledger(tmp_path / "b", line("1", model="made-up-model-2"))
    done = subprocess.run(
        [
            sys.executable,
            "-I",
            str(HERE / "harness_compare.py"),
            "--before",
            str(a),
            "--after",
            str(b),
        ],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 1 and "model id differs" in done.stdout
    assert "made-up-model" not in done.stdout + done.stderr


def test_compare_reads_workflow_run_records(tmp_path):
    rec = {
        "task": "issue-7",
        "model": "m",
        "outcome": "pr_ready",
        "totals": {"tokens": {"total": 5}, "turns": 2},
    }
    (tmp_path / "r.json").write_text(json.dumps(rec))
    rows = harness_compare.records(tmp_path / "r.json")
    assert rows == [{"task": "issue-7", "model": "m", "ok": True, "tokens": 5, "turns": 2}]


def card(yield_, revert7, lead=10.0, wait=5.0, turns=20.0, rework=3, revert30=None):
    return {
        "gate_first_pass_yield": {"value": yield_},
        "reverts": {"within_7_days": {"value": revert7}, "within_30_days": {"value": revert30}},
        "lead_time_hours": {"ticket_to_merge": {"median": lead}},
        "review_wait_hours": {"factory": {"median": wait}},
        "usage_per_merged_pr": {"turns": turns},
        "rework_rounds": {"total": rework},
    }


def test_a_better_yield_with_more_reverts_is_flagged():
    found = counter_metrics.check(card(0.5, 0.0), card(0.8, 0.2))
    assert [f["headline"] for f in found] == ["gate_first_pass_yield.value"]


def test_faster_merges_with_no_review_wait_are_flagged_and_a_clean_improvement_is_not():
    found = counter_metrics.check(card(0.5, 0.0, lead=10, wait=5), card(0.5, 0.0, lead=2, wait=0.1))
    assert [f["counter"] for f in found] == ["review_wait_hours.factory.median"]
    assert counter_metrics.check(card(0.5, 0.1), card(0.7, 0.05)) == []
    assert counter_metrics.check(card(None, None), card(0.7, 0.05)) == []
