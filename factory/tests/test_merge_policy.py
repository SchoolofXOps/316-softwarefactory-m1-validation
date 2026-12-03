"""merge_policy.py: four outcomes, decided by code from facts, failing closed.

Outcomes: ready_for_human_merge, needs_code_owner, blocked, merge_without_human_review.
The fourth was implemented and switched off in Module 8. Module 13 switches it on for one task
class, and the class now comes from trusted code (`task_class`) and factory/autonomy.yaml, never
from a `class:` label (test_m13_merge_policy.py has the Module 13 rules).
"""

import itertools
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import autonomy  # noqa: E402
import merge_policy as mp  # noqa: E402

HEAD = "a" * 40
OLD = "b" * 40
TREE = "t" * 40
OFF = {"merge_without_human_review": {"enabled": False, "task_classes": []}}
ON = {"merge_without_human_review": {"enabled": True, "task_classes": ["docs"]}}
# Module 13: the class that may merge on its own, its grant, and the live facts it needs.
DEP_ON = {"merge_without_human_review": {"enabled": True, "task_classes": ["dependency-update"]}}
GRANTS = autonomy.loads(
    "version: 1\nclasses:\n  dependency-update:\n    low:\n      level: merge\n"
    '      reason: "Lock-file bumps of packages we already use."\n'
    '      approved_by: alice\n      approved_at: "2026-12-03"\n'
)
DEP = {
    "task_class": "dependency-update",
    "paths": ["uv.lock"],
    "autonomy": {"provenance_ok": True, "owners": ["alice"], "demotions": []},
}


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
        "instructions_changed": False,  # Module 12: a fact policy_facts.py now collects
    }
    facts.update(kw)
    return facts


def outcome(facts, settings=OFF):
    return mp.decide(facts, settings)["outcome"]


# --- the four outcomes ---------------------------------------------------------------------------


def test_all_green_medium_is_ready_for_a_human_to_merge():
    assert outcome(green()) == "ready_for_human_merge"


def test_all_green_low_is_ready_for_a_human_when_the_switch_is_off():
    assert outcome(green(tier="low", behavior_changed=False, labels=["class:docs"])) == (
        "ready_for_human_merge"
    )


def test_high_tier_needs_a_code_owner():
    assert outcome(green(tier="high", behavior_changed=False)) == "needs_code_owner"


def test_high_tier_with_the_code_owners_approval_is_ready_for_a_human():
    assert outcome(green(tier="high", code_owner_approved=True)) == "ready_for_human_merge"


def test_anything_missing_or_failing_is_blocked():
    assert outcome(green(review={"verdict": "fail", "head": HEAD})) == "blocked"


def test_blocked_comes_before_needs_a_code_owner():
    facts = green(tier="high", review={"verdict": "fail", "head": HEAD})
    assert outcome(facts) == "blocked"


def test_switched_on_a_green_low_change_of_an_allowed_class_merges_without_a_human():
    # Module 13: the class is recognised by trusted code and granted merge in autonomy.yaml.
    facts = green(tier="low", behavior_changed=False, **DEP)
    assert mp.decide(facts, DEP_ON, GRANTS)["outcome"] == "merge_without_human_review"


def test_a_class_label_alone_no_longer_merges_anything_module_13():
    facts = green(tier="low", behavior_changed=False, labels=["class:docs"])
    assert outcome(facts, ON) == "ready_for_human_merge"


# --- fail closed: evidence --------------------------------------------------------------------


@pytest.mark.parametrize(
    "key,value,why",
    [
        ("checks", None, "checks"),
        ("checks", {"state": "failure", "head": HEAD, "tree": TREE}, "checks"),
        ("checks", {"state": "pending", "head": HEAD, "tree": TREE}, "checks"),
        ("checks", {"state": "success", "head": OLD, "tree": TREE}, "older commit"),
        ("checks", {"state": "success", "head": HEAD, "tree": "other"}, "tree"),
        ("scenarios", None, "scenarios"),
        ("scenarios", {"state": "failure", "head": HEAD, "tree": TREE}, "scenarios"),
        ("scenarios", {"state": "success", "head": OLD, "tree": TREE}, "older commit"),
        ("scenarios", {"state": "success", "head": HEAD, "tree": "other"}, "tree"),
        ("review", None, "review"),
        ("review", {"verdict": "unusable", "head": HEAD}, "review"),
        ("review", {"verdict": "pass", "head": OLD}, "older commit"),
        ("review", {"verdict": "PASS", "head": HEAD}, "review"),
        ("review", {"verdict": "pass"}, "older commit"),
        ("description", None, "description"),
        ("description", {"state": "mismatch", "head": HEAD}, "description"),
        ("description", {"state": "ok", "head": OLD}, "older commit"),
        ("state", "closed", "not open"),
        ("state", "merged", "not open"),
        ("head_sha", "", "head"),
        ("head_sha", None, "head"),
        ("head_tree", "", "tree"),
        ("tier", "extreme", "tier"),
        ("tier", None, "tier"),
        ("labels", ["needs-human"], "needs-human"),
    ],
)
def test_missing_stale_or_failed_evidence_blocks_and_says_why(key, value, why):
    facts = green(**{key: value})
    result = mp.decide(facts, ON)
    assert result["outcome"] == "blocked"
    assert any(why in r for r in result["reasons"]), result["reasons"]


def test_scenarios_are_not_required_when_no_behaviour_changed():
    facts = green(tier="high", behavior_changed=False, scenarios=None)
    assert outcome(facts) == "needs_code_owner"


def test_scenarios_are_required_when_behaviour_changed():
    assert outcome(green(scenarios=None)) == "blocked"


def test_a_missing_key_is_the_same_as_none():
    facts = green()
    del facts["review"]
    assert outcome(facts) == "blocked"


def test_every_reason_is_listed_not_only_the_first():
    facts = green(review=None, checks=None, description=None)
    assert len(mp.decide(facts, OFF)["reasons"]) >= 3


def test_a_draft_is_noted_but_does_not_change_the_class_of_outcome():
    result = mp.decide(green(draft=True), OFF)
    assert result["outcome"] == "ready_for_human_merge"
    assert any("draft" in n for n in result["notes"])


# --- the switch ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "settings",
    [
        {},
        None,
        "on",
        {"merge_without_human_review": None},
        {"merge_without_human_review": {}},
        {"merge_without_human_review": {"enabled": "true", "task_classes": ["docs"]}},
        {"merge_without_human_review": {"enabled": 1, "task_classes": ["docs"]}},
        {"merge_without_human_review": {"enabled": True}},
        {"merge_without_human_review": {"enabled": True, "task_classes": []}},
        {"merge_without_human_review": {"enabled": True, "task_classes": "docs"}},
    ],
)
def test_anything_but_a_plain_true_with_a_class_list_leaves_the_switch_off(settings):
    facts = green(tier="low", behavior_changed=False, labels=["class:docs"])
    assert outcome(facts, settings) == "ready_for_human_merge"


def test_the_class_must_be_in_the_list_and_exactly_one():
    base = {"tier": "low", "behavior_changed": False}
    assert outcome(green(**base, labels=["class:other"]), ON) == "ready_for_human_merge"
    assert outcome(green(**base, labels=[]), ON) == "ready_for_human_merge"
    both = ["class:docs", "class:other"]
    assert outcome(green(**base, labels=both), ON) == "ready_for_human_merge"


def test_switched_on_still_never_merges_medium_or_high():
    for tier in ("medium", "high"):
        facts = green(tier=tier, labels=["class:docs"], code_owner_approved=True)
        assert outcome(facts, ON) == "ready_for_human_merge"


def test_the_shipped_setting_file_switches_it_on_for_dependency_updates_only_module_13():
    path = Path(__file__).resolve().parents[1] / "merge-policy.json"
    data = json.loads(path.read_text())
    assert data == DEP_ON


def test_load_settings_falls_back_to_off_on_a_broken_file(tmp_path):
    p = tmp_path / "s.json"
    p.write_text("{not json")
    assert mp.load_settings(p)["merge_without_human_review"]["enabled"] is False
    assert (
        mp.load_settings(tmp_path / "missing.json")["merge_without_human_review"]["enabled"]
        is False
    )


# --- every combination class ----------------------------------------------------------------


STATES = ("open", "closed")
TIERS = ("low", "medium", "high", "weird")
EVIDENCE = ("good", "missing", "failed", "stale")
OWNER = (False, True)
CLASSES = ({}, DEP)  # Module 13: no class, or a recognised dependency update with live facts
BEHAVIOUR = (False, True)


def evidence(kind, key):
    if kind == "missing":
        return None
    head = OLD if kind == "stale" else HEAD
    if key == "review":
        return {"verdict": "fail" if kind == "failed" else "pass", "head": head}
    if key == "description":
        return {"state": "mismatch" if kind == "failed" else "ok", "head": head}
    return {"state": "failure" if kind == "failed" else "success", "head": head, "tree": TREE}


def all_cases():
    for st, tier, chk, scn, rev, desc, own, cls, beh in itertools.product(
        STATES, TIERS, EVIDENCE, EVIDENCE, EVIDENCE, EVIDENCE, OWNER, CLASSES, BEHAVIOUR
    ):
        yield {
            "facts": green(
                state=st,
                tier=tier,
                checks=evidence(chk, "checks"),
                scenarios=evidence(scn, "scenarios"),
                review=evidence(rev, "review"),
                description=evidence(desc, "description"),
                code_owner_approved=own,
                behavior_changed=beh,
                **cls,
            ),
            "all_good": st == "open"
            and tier != "weird"
            and chk == rev == desc == "good"
            and (scn == "good" or not beh),
        }


@pytest.mark.parametrize("settings", [OFF, DEP_ON], ids=["off", "on"])
def test_over_every_combination_the_outcome_is_one_of_four_and_fails_closed(settings):
    seen = set()
    n = 0
    for case in all_cases():
        n += 1
        facts = case["facts"]
        got = mp.decide(facts, settings, GRANTS)["outcome"]
        seen.add(got)
        assert got in mp.OUTCOMES
        if not case["all_good"]:
            assert got == "blocked", facts
            continue
        assert got != "blocked"
        if facts["tier"] == "high" and not facts["code_owner_approved"]:
            assert got == "needs_code_owner"
        if got == "merge_without_human_review":
            assert settings is DEP_ON and facts["tier"] == "low"
            assert facts.get("task_class") == "dependency-update"
        if settings is OFF:
            assert got != "merge_without_human_review"
    assert n == 2 * 4 * 4**4 * 2 * 2 * 2
    assert seen == (
        set(mp.OUTCOMES)
        if settings is DEP_ON
        else set(mp.OUTCOMES) - {"merge_without_human_review"}
    ) - {"needs_human"}  # no `incomplete` gate in this state space (test_m14_secfix)


def test_status_for_an_outcome():
    assert mp.status_for("blocked")[0] == "failure"
    assert mp.status_for("needs_code_owner")[0] == "pending"
    assert mp.status_for("ready_for_human_merge")[0] == "success"
    assert mp.status_for("merge_without_human_review")[0] == "success"
    assert mp.status_for("nonsense")[0] == "failure"


def test_the_reason_for_a_failed_description_check_names_the_findings():
    facts = green(
        description={
            "state": "mismatch",
            "head": HEAD,
            "findings": [
                {"code": "names_missing_file", "severity": "error", "detail": "x"},
                {"code": "unmentioned_file", "severity": "warn", "detail": "y"},
            ],
        }
    )
    reasons = mp.decide(facts, OFF)["reasons"]
    assert any("names_missing_file" in r for r in reasons)
    assert not any("unmentioned_file" in r for r in reasons)
