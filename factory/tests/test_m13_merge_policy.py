"""Module 13: the merge policy reads factory/autonomy.yaml.

The fourth outcome, merge_without_human_review, now needs all of:
  - the switch in factory/merge-policy.json on, with the class listed;
  - a task class that trusted code recognised from the change (`task_class`), not a label;
  - that class at `merge` for the change's tier in autonomy.yaml, after provenance and demotions;
  - no instruction file, factory policy or protected path in the change (uv.lock excepted for a
    recognised dependency update), and not high tier;
  - every piece of evidence good, as before.
Everything else keeps the Module 8 and Module 12 rules.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import autonomy  # noqa: E402
import merge_policy as mp  # noqa: E402

HERE = Path(__file__).resolve().parents[1]
HEAD = "a" * 40
TREE = "t" * 40
ON = {"merge_without_human_review": {"enabled": True, "task_classes": ["dependency-update"]}}
OFF = {"merge_without_human_review": {"enabled": False, "task_classes": ["dependency-update"]}}
GRANT_AT = "2026-12-03T10:15Z"


def grants_text(low="merge", medium="patch", docs="merge"):
    return f"""version: 1
classes:
  dependency-update:
    low:
      level: {low}
      reason: "Lock-file bumps of packages we already use, every gate green."
      approved_by: alice
      approved_at: "{GRANT_AT}"
    medium:
      level: {medium}
      reason: "A major bump changes behaviour: a person reads it first."
      approved_by: alice
      approved_at: "{GRANT_AT}"
  docs:
    low:
      level: {docs}
      reason: "Documentation only, with every gate green."
      approved_by: alice
      approved_at: "{GRANT_AT}"
"""


GRANTS = autonomy.loads(grants_text())
LIVE = {"provenance_ok": True, "owners": ["alice"], "demotions": []}


def dep(**kw):
    facts = {
        "state": "open",
        "draft": False,
        "head_sha": HEAD,
        "head_tree": TREE,
        "tier": "low",
        "behavior_changed": False,
        "labels": ["class:dependency-update"],
        "checks": {"state": "success", "head": HEAD, "tree": TREE},
        "scenarios": None,
        "review": {"verdict": "pass", "head": HEAD},
        "description": {"state": "ok", "head": HEAD},
        "code_owner_approved": False,
        "instructions_changed": False,
        "paths": ["uv.lock"],
        "task_class": "dependency-update",
        "autonomy": LIVE,
    }
    facts.update(kw)
    return facts


def outcome(facts, settings=ON, grants=GRANTS):
    return mp.decide(facts, settings, grants)["outcome"]


def test_a_green_recognised_update_at_merge_merges_without_a_human():
    result = mp.decide(dep(), ON, GRANTS)
    assert result["outcome"] == "merge_without_human_review"
    assert any("autonomy.yaml" in n for n in result["notes"])


def test_a_blocker_the_trusted_jobs_saw_blocks_the_merge_and_is_said():
    facts = dep(blockers=["the default branch moved since the check; check again"])
    result = mp.decide(facts, ON, GRANTS)
    assert result["outcome"] == "blocked"
    assert any("moved" in r for r in result["reasons"])


@pytest.mark.parametrize("blockers", [None, []])
def test_no_blockers_changes_nothing(blockers):
    assert outcome(dep(blockers=blockers)) == "merge_without_human_review"


@pytest.mark.parametrize("blockers", ["not a list", [""], [3], {"a": 1}])
def test_a_malformed_blockers_fact_blocks(blockers):
    assert outcome(dep(blockers=blockers)) == "blocked"


def test_the_shipped_grants_keep_a_person_on_every_merge():
    assert outcome(dep(), ON, autonomy.load(HERE / "autonomy.yaml")) == "ready_for_human_merge"


def test_without_grants_nothing_merges_on_its_own():
    assert mp.decide(dep(), ON)["outcome"] == "ready_for_human_merge"


@pytest.mark.parametrize(
    "facts",
    [
        dep(task_class=None),
        dep(task_class="docs", paths=["docs/guide.md"]),
        dep(task_class="Dependency-Update"),
        dep(task_class=["dependency-update"]),
        dep(autonomy={}),
        dep(autonomy={"provenance_ok": False, "demotions": []}),
        dep(autonomy=None),
    ],
    ids=[
        "no-class",
        "docs-not-recognised",
        "odd-case",
        "not-a-string",
        "no-live",
        "no-provenance",
        "live-none",
    ],
)
def test_anything_short_of_a_recognised_class_with_provenance_keeps_a_person(facts):
    assert outcome(facts) == "ready_for_human_merge"


def test_a_label_alone_never_makes_a_class():
    assert outcome(dep(task_class=None, labels=["class:dependency-update"])) == (
        "ready_for_human_merge"
    )


def test_a_demotion_record_drops_the_class_to_repair_and_says_why():
    record = {"class": "dependency-update", "tier": "low", "from": "merge", "to": "repair",
              "grant": GRANT_AT, "pr": 41}  # fmt: skip
    live = {**LIVE, "demotions": [record]}
    result = mp.decide(dep(autonomy=live), ON, GRANTS)
    assert result["outcome"] == "ready_for_human_merge"
    assert any("#41" in n for n in result["notes"])


def test_the_switch_off_or_the_class_not_listed_keeps_a_person():
    assert outcome(dep(), OFF) == "ready_for_human_merge"
    other = {"merge_without_human_review": {"enabled": True, "task_classes": ["docs"]}}
    assert outcome(dep(), other) == "ready_for_human_merge"


def test_the_grant_is_per_tier():
    assert outcome(dep(tier="medium")) == "ready_for_human_merge"
    grants = autonomy.loads(grants_text(medium="merge"))
    assert outcome(dep(tier="medium"), ON, grants) == "merge_without_human_review"


@pytest.mark.parametrize(
    "path",
    [
        "factory/autonomy.yaml",
        "factory/merge-policy.json",
        "factory/merge_policy.py",
        ".github/workflows/dependency-update.yml",
        ".github/CODEOWNERS",
        "pyproject.toml",
        "sandbox/sandbox.sh",
        "Dockerfile",
        "app/metrics.py",
    ],
)
def test_policy_and_protected_paths_never_merge_whatever_the_file_says(path):
    for tier in ("low", "medium"):
        grants = autonomy.loads(grants_text(low="merge", medium="merge"))
        facts = dep(tier=tier, paths=["uv.lock", path])
        result = mp.decide(facts, ON, grants)
        assert result["outcome"] == "ready_for_human_merge", (path, tier)
        assert any(path in n for n in result["notes"])


@pytest.mark.parametrize(
    "path",
    [
        "AGENTS.md",
        "CLAUDE.md",
        ".claude/settings.json",
        "factory/prompts/reviewer.md",
        "docs/lessons-learned.md",
    ],
)
def test_instruction_files_never_merge_and_need_a_code_owner(path):
    facts = dep(paths=["uv.lock", path], instructions_changed=True)
    assert outcome(facts) == "needs_code_owner"
    facts = dep(paths=["uv.lock", path], instructions_changed=True, code_owner_approved=True)
    assert outcome(facts) == "ready_for_human_merge"


def test_even_a_wrong_instructions_fact_cannot_merge_an_instruction_file():
    assert outcome(dep(paths=["uv.lock", "AGENTS.md"])) == "ready_for_human_merge"


def test_high_tier_never_merges_on_its_own():
    facts = dep(tier="high", code_owner_approved=True)
    assert outcome(facts) == "ready_for_human_merge"


def test_failed_or_stale_evidence_still_blocks_a_class_at_merge():
    assert outcome(dep(checks={"state": "failure", "head": HEAD, "tree": TREE})) == "blocked"
    assert outcome(dep(review={"verdict": "pass", "head": "b" * 40})) == "blocked"
    assert outcome(dep(labels=["class:dependency-update", "needs-human"])) == "blocked"


def test_the_shipped_setting_switches_the_fourth_outcome_on_for_dependency_updates_only():
    data = json.loads((HERE / "merge-policy.json").read_text())
    assert data == ON


def test_the_command_line_reads_the_autonomy_file(tmp_path):
    (tmp_path / "facts.json").write_text(json.dumps(dep()))
    (tmp_path / "settings.json").write_text(json.dumps(ON))
    (tmp_path / "autonomy.yaml").write_text(grants_text())
    cmd = [sys.executable, "-I", str(HERE / "merge_policy.py"), "decide",
           "--facts", str(tmp_path / "facts.json"),
           "--settings", str(tmp_path / "settings.json")]  # fmt: skip
    with_file = subprocess.run(cmd + ["--autonomy", str(tmp_path / "autonomy.yaml")],
                               capture_output=True, text=True, check=True)  # fmt: skip
    assert json.loads(with_file.stdout)["outcome"] == "merge_without_human_review"
    shipped = subprocess.run(cmd, capture_output=True, text=True, check=True)
    assert json.loads(shipped.stdout)["outcome"] == "ready_for_human_merge"
