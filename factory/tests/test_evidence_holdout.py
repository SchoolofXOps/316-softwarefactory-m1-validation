"""The evidence block names what the scenarios ran against, and says so loudly when it differs."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import evidence  # noqa: E402

TREE = "c" * 40
META = {
    "repository": "r",
    "issue_number": 5,
    "run_id": "1",
    "base_sha": "a" * 40,
    "head_sha": "b" * 40,
    "branch": "factory/issue-5",
    "acceptance": "none",
    "max_rounds": 2,
    "head_tree": TREE,
}
GATES = {
    "round": 0,
    "passed": True,
    "gates": [{"name": "tests", "command": "uv run pytest -q", "exit_code": 0, "seconds": 1}],
}
HOLDOUT = {
    "verdict": "pass",
    "candidate": {"tree": TREE, "tree_unchanged_during_run": True},
    "scenarios_sha256": "d" * 64,
    "evaluator_commit": "e" * 40,
    "totals": {"passed": 11, "failed": 0, "errored": 0, "not_applicable": 2},
    "categories": {
        "concurrency": {"passed": 3, "failed": 0, "errored": 0, "not_applicable": 2},
        "notification": {"passed": 5, "failed": 0, "errored": 0, "not_applicable": 0},
    },
}
BINDING = {"base": "a" * 40, "patch_sha256": "f" * 64, "tree": TREE}


def make(tmp_path, holdout=HOLDOUT, binding=BINDING, meta=META):
    (tmp_path / "gates-0.json").write_text(json.dumps(GATES))
    (tmp_path / "meta.json").write_text(json.dumps(meta))
    if holdout is not None:
        (tmp_path / "holdout.json").write_text(json.dumps(holdout))
    if binding is not None:
        (tmp_path / "binding.json").write_text(json.dumps(binding))
    return evidence.build(tmp_path)


def test_without_holdout_files_there_is_no_holdout_section_so_module_6_runs_read_the_same(tmp_path):
    assert "Holdout" not in make(tmp_path, holdout=None, binding=None)


def test_the_section_names_the_tree_the_patch_hash_and_the_scenario_set(tmp_path):
    text = make(tmp_path)
    assert "### Holdout scenarios" in text
    assert TREE in text and "f" * 64 in text and "d" * 64 in text and "e" * 40 in text


def test_the_section_gives_categories_and_counts_and_no_scenario_names(tmp_path):
    text = make(tmp_path)
    assert "concurrency" in text and "notification" in text
    assert "11 passed" in text and "2 not applicable" in text


def test_when_the_commit_tree_equals_the_evaluated_tree_it_says_bound(tmp_path):
    text = make(tmp_path)
    assert "Scenarios ran against this commit's files | yes" in text


def test_when_the_trees_differ_it_says_no_and_names_both(tmp_path):
    text = make(tmp_path, meta={**META, "head_tree": "9" * 40})
    assert "Scenarios ran against this commit's files | NO" in text
    assert TREE in text and "9" * 40 in text


def test_when_the_commit_tree_is_not_recorded_it_does_not_claim_a_binding(tmp_path):
    meta = {k: v for k, v in META.items() if k != "head_tree"}
    text = make(tmp_path, meta=meta)
    assert "Scenarios ran against this commit's files | not recorded" in text
