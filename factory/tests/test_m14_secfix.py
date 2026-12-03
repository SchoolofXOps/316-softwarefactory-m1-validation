"""Module 14 security review, H1: the holdout gate must see the feature's own scenarios run.

- the expected categories come from `holdout:<category>` labels a writer applied;
- three jobs pass them to `bind.py decide --expect` (implementer evaluate, rework evaluate,
  reviewer scenarios), from a trusted job's output, never from the pull request;
- a gate with no expectation and a category that only ran "not applicable" is `incomplete`, and the
  merge policy sends that to a person;
- files the agent reads do not explain how a scenario becomes "not applicable" or name the hidden
  category.
"""

import os
import re
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "factory"))

import merge_policy as mp  # noqa: E402
import policy_facts as pf  # noqa: E402

DIR = Path(os.environ.get("FACTORY_WORKFLOWS_DIR", ROOT / ".github" / "workflows"))
HEAD = "a" * 40
TREE = "t" * 40


def load(name):
    document = yaml.safe_load((DIR / name).read_text())
    return document["jobs"]


def run_text(job, step_name_part):
    for step in job["steps"]:
        if step_name_part in (step.get("name") or "") or step_name_part == step.get("id"):
            return step
    raise AssertionError(f"no step {step_name_part}")


# --- the three jobs pass --expect from a trusted output ---------------------------------------

CASES = [
    ("implementer.yml", "authorise", "evaluate"),
    ("rework.yml", "prepare", "evaluate"),
    ("reviewer.yml", "prepare", "scenarios"),
]


@pytest.mark.parametrize("file,source,job", CASES)
def test_the_source_job_outputs_the_expected_categories(file, source, job):
    jobs = load(file)
    assert "expect" in jobs[source]["outputs"]
    assert "holdout_expect.py" in yaml.safe_dump(jobs[source]["steps"])


@pytest.mark.parametrize("file,source,job", CASES)
def test_the_deciding_job_passes_expect_from_the_trusted_output_through_env(file, source, job):
    jobs = load(file)
    step = run_text(jobs[job], "decide")
    assert step["env"]["EXPECT"] == f"${{{{ needs.{source}.outputs.expect }}}}"
    assert "bind.py decide" in step["run"] and '--expect "$EXPECT"' in step["run"]
    assert "${{" not in step["run"]
    assert source in jobs[job]["needs"]


@pytest.mark.parametrize("file,source,job", CASES)
def test_the_source_job_may_read_issues_and_runs_no_pull_request_code(file, source, job):
    jobs = load(file)
    perms = jobs[source]["permissions"]
    assert perms.get("issues") == "read"
    assert "write" not in perms.values()


def test_the_reviewer_posts_an_incomplete_gate_as_incomplete():
    text = (DIR / "reviewer.yml").read_text()
    assert 'SC_VERDICT" = "incomplete"' in text
    assert "incomplete tree=" in text


def test_the_implementer_does_not_publish_an_incomplete_gate():
    jobs = load("implementer.yml")
    assert "needs.evaluate.outputs.verdict == 'pass'" in jobs["publish"]["if"]


# --- the policy sends an incomplete gate to a person ---------------------------------------------


def green(**kw):
    facts = {
        "state": "open",
        "draft": False,
        "head_sha": HEAD,
        "head_tree": TREE,
        "tier": "medium",
        "behavior_changed": True,
        "labels": [],
        "checks": {"state": "success", "head": HEAD, "tree": TREE},
        "scenarios": {"state": "success", "head": HEAD, "tree": TREE},
        "review": {"verdict": "pass", "head": HEAD},
        "description": {"state": "ok", "head": HEAD},
        "code_owner_approved": False,
        "instructions_changed": False,
    }
    facts.update(kw)
    return facts


INCOMPLETE = {"state": "failure", "head": HEAD, "tree": TREE, "incomplete": True}


def test_an_incomplete_scenario_gate_needs_a_person():
    result = mp.decide(green(scenarios=INCOMPLETE), mp.OFF if hasattr(mp, "OFF") else {})
    assert result["outcome"] == "needs_human"
    assert any("ran nothing" in r or "incomplete" in r for r in result["reasons"])


def test_an_incomplete_gate_beside_another_failure_is_blocked():
    facts = green(scenarios=INCOMPLETE, checks={"state": "failure", "head": HEAD, "tree": TREE})
    assert mp.decide(facts, {})["outcome"] == "blocked"


def test_an_incomplete_gate_for_an_older_commit_is_blocked():
    facts = green(scenarios={**INCOMPLETE, "head": "b" * 40})
    assert mp.decide(facts, {})["outcome"] == "blocked"


def test_an_incomplete_gate_never_merges_without_a_person_even_at_merge_level():
    facts = green(scenarios=INCOMPLETE, tier="low", task_class="dependency-update")
    assert mp.decide(facts, {})["outcome"] == "needs_human"


def test_the_status_for_needs_human_is_pending():
    assert mp.status_for("needs_human")[0] == "pending"
    assert "needs_human" in mp.OUTCOMES


def test_the_scenario_status_description_incomplete_becomes_the_incomplete_fact():
    status = {
        "context": "factory/scenarios",
        "state": "failure",
        "description": f"incomplete tree={TREE}",
        "creator": {"login": "github-actions[bot]"},
    }
    got = pf.assemble(
        {"state": "OPEN", "isDraft": False, "headRefOid": HEAD, "labels": []},
        [status],
        [],
        {"head_sha": HEAD, "tier": "low", "behavior_changed": True, "paths": []},
        [],
        TREE,
    )
    assert got["scenarios"]["incomplete"] is True
    assert got["scenarios"]["tree"] == TREE


def test_a_failed_scenario_status_is_not_incomplete():
    status = {
        "context": "factory/scenarios",
        "state": "failure",
        "description": f"fail tree={TREE}",
        "creator": {"login": "github-actions[bot]"},
    }
    got = pf.assemble(
        {"state": "OPEN", "isDraft": False, "headRefOid": HEAD, "labels": []},
        [status],
        [],
        {"head_sha": HEAD, "tier": "low", "behavior_changed": True, "paths": []},
        [],
        TREE,
    )
    assert not got["scenarios"].get("incomplete")


# --- the agent-readable files do not carry the recipe --------------------------------------------


def test_the_evidence_text_does_not_explain_how_a_scenario_becomes_not_applicable():
    text = (ROOT / "factory" / "evidence.py").read_text()
    assert "does not declare the route" not in text
    assert "route it needs" not in text


def test_report_does_not_name_the_hidden_category():
    text = (ROOT / "factory" / "report.py").read_text()
    assert "default waitlist" not in text
    assert 'default="waitlist"' not in text
    assert not re.search(r"default: waitlist", text)


def test_the_report_tests_do_not_give_the_size_or_name_of_the_hidden_set():
    text = (ROOT / "factory" / "tests" / "test_report.py").read_text()
    assert '"waitlist": {' not in text
    assert 'categories"]["waitlist"]' not in text
    assert '"expect_category": "waitlist"' not in text
