"""Module 13: factory/autonomy.yaml and its loader (factory/autonomy.py).

What these tests hold the loader to:
  - the file is read strictly; anything it does not know (a class, a tier, a level, a key, a
    YAML feature) fails closed to the lowest level, observe;
  - a grant without a written reason, who approved it, or when, counts as observe;
  - only a class the factory recognises from the change itself can reach merge;
  - merge counts only with provenance (the file's last change was approved by a code owner);
  - a demotion record lowers a level and never raises one, and only a new grant clears it;
  - instruction files, factory policy and protected paths never merge, whatever the file says;
  - the sampling audit and the demotion window are deterministic parameters.
"""

import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import autonomy as au  # noqa: E402

SHIPPED = Path(__file__).resolve().parents[1] / "autonomy.yaml"

GOOD = """\
# a comment
version: 1
classes:
  dependency-update:
    low:
      level: merge
      reason: "Lock-file bumps of packages we already use; every gate runs with the new version."
      approved_by: alice
      approved_at: "2026-12-03T10:15Z"
    medium:
      level: patch   # an inline comment
      reason: 'A major bump changes behaviour: a person reads it.'
      approved_by: alice
      approved_at: 2026-12-01
  docs:
    low:
      level: merge
      reason: "Documentation only, every gate green, sampled one in five."
      approved_by: alice
      approved_at: "2026-12-01"
"""

LIVE_OK = {"provenance_ok": True, "owners": ["alice"], "demotions": []}


def with_records(*records):
    return {**LIVE_OK, "demotions": list(records)}


def load(text):
    return au.loads(text)


# --- the ladder ----------------------------------------------------------------------------------


def test_the_ladder_is_observe_propose_patch_repair_merge():
    assert au.LADDER == ("observe", "propose", "patch", "repair", "merge")


def test_lower_and_one_below():
    assert au.lower("merge", "patch") == "patch"
    assert au.lower("observe", "merge") == "observe"
    assert au.one_below("merge") == "repair"
    assert au.one_below("observe") == "observe"
    assert au.one_below("nonsense") == "observe"


# --- strict loading ------------------------------------------------------------------------------


def test_a_good_file_loads_every_grant_with_its_reason_who_and_when():
    grants = load(GOOD)
    assert grants.errors == []
    g = grants.get("dependency-update", "low")
    assert (g.level, g.approved_by, g.approved_at) == ("merge", "alice", "2026-12-03T10:15Z")
    assert g.reason.startswith("Lock-file bumps")
    assert grants.get("dependency-update", "medium").level == "patch"
    assert grants.get("dependency-update", "medium").reason.startswith("A major bump")


def test_the_strict_reader_agrees_with_pyyaml_on_the_shipped_file():
    text = SHIPPED.read_text()
    assert au.parse(text) == yaml.safe_load(text)


def test_the_file_is_valid_and_grants_merge_only_to_a_recognised_class():
    # True of the starting file and of the file after the lab's promotion (found by the live
    # checks: an earlier version of this test pinned the starting grants).
    grants = au.load(SHIPPED)
    assert grants.errors == []
    assert all(g.level != "merge" or g.klass in au.RECOGNISED for g in grants.all())
    assert grants.get("dependency-update", "low").level in ("patch", "repair", "merge")


def test_a_grant_still_at_its_starting_level_names_the_placeholder_owner():
    for g in au.load(SHIPPED).all():
        assert g.approved_by == "OWNER" or g.approved_at[10:11] == "T"


@pytest.mark.parametrize(
    "klass,tier", [("nonsense", "low"), ("docs", "extreme"), (None, "low"), ("docs", None)]
)
def test_an_unknown_class_or_tier_is_observe(klass, tier):
    assert au.granted(load(GOOD), klass, tier) == "observe"


def test_a_class_or_tier_the_file_does_not_list_is_observe():
    assert au.granted(load(GOOD), "docs", "medium") == "observe"
    assert au.granted(load(GOOD), "feature", "low") == "observe"


def _swap(old, new, text=GOOD):
    assert old in text
    return text.replace(old, new, 1)


@pytest.mark.parametrize(
    "old,new,why",
    [
        ("level: merge", "level: autopilot", "level"),
        ("level: merge", "level: Merge", "level"),
        ("level: merge", 'level: ""', "level"),
        ('      reason: "Lock-file bumps of packages we already use; every gate runs with the new '
         'version."\n', "", "reason"),
        ('reason: "Lock-file bumps of packages we already use; every gate runs with the new '
         'version."', 'reason: "ok"', "reason"),
        ("      approved_by: alice\n", "", "approved_by"),
        ("approved_by: alice", "approved_by: not a login!", "approved_by"),
        ('      approved_at: "2026-12-03T10:15Z"\n', "", "approved_at"),
        ('approved_at: "2026-12-03T10:15Z"', 'approved_at: "yesterday"', "approved_at"),
        ('approved_at: "2026-12-03T10:15Z"', 'approved_at: "2026-13-45"', "approved_at"),
        ("      approved_by: alice\n", "      approved_by: alice\n      expires: never\n", "key"),
    ],
)
def test_a_grant_that_is_not_complete_and_exact_is_observe_and_reported(old, new, why):
    grants = load(_swap(old, new))
    assert au.granted(grants, "dependency-update", "low") == "observe"
    assert any(why in e for e in grants.errors), grants.errors
    # The other grants in the same file are not affected.
    assert au.granted(grants, "docs", "low") == "merge"


def test_an_unknown_class_in_the_file_is_reported_and_ignored():
    text = GOOD + "  everything:\n    low:\n      level: merge\n"
    grants = load(text)
    assert any("everything" in e for e in grants.errors)
    assert au.granted(grants, "everything", "low") == "observe"
    assert au.granted(grants, "docs", "low") == "merge"


def test_an_unknown_tier_in_the_file_is_reported_and_ignored():
    text = _swap("    medium:", "    urgent:")
    grants = load(text)
    assert any("urgent" in e for e in grants.errors)


@pytest.mark.parametrize(
    "text,why",
    [
        ("", "empty"),
        ("version: 2\nclasses:\n", "version"),
        ("classes:\n", "version"),
        (GOOD.replace("version: 1\n", "version: 1\nextra: yes\n"), "extra"),
        (GOOD.replace("  docs:", "\tdocs:"), "tab"),
        (GOOD.replace("level: patch", "level: &a patch"), "anchor"),
        (GOOD.replace("level: patch", "level: !!str patch"), "tag"),
        (GOOD.replace("level: patch", "level: {x: 1}"), "flow"),
        (GOOD.replace("level: patch", "level: [patch]"), "flow"),
        (GOOD.replace("level: patch", "level: |"), "block"),
        (GOOD + "  docs:\n    low:\n      level: patch\n", "duplicate"),
        (GOOD.replace("    medium:", "   medium:"), "indent"),
        ("---\n" + GOOD, "document"),
        ('version: 1\nclasses:\n  docs:\n    low:\n      reason: "unclosed\n', "quote"),
        ("- version: 1\n", "list"),
    ],
)
def test_a_file_outside_the_strict_subset_fails_closed_for_every_grant(text, why):
    grants = load(text)
    assert grants.errors, why
    assert au.granted(grants, "docs", "low") == "observe"
    assert au.granted(grants, "dependency-update", "low") == "observe"


def test_a_missing_or_unreadable_file_fails_closed(tmp_path):
    grants = au.load(tmp_path / "missing.yaml")
    assert grants.errors and au.granted(grants, "docs", "low") == "observe"


# --- effective level: recognised classes, provenance, demotions -----------------------------------


def test_merge_with_provenance_and_no_demotion_stays_merge():
    level, _ = au.effective(load(GOOD), "dependency-update", "low", LIVE_OK)
    assert level == "merge"


def test_a_class_the_factory_cannot_recognise_from_the_change_stops_at_repair():
    level, notes = au.effective(load(GOOD), "docs", "low", LIVE_OK)
    assert level == "repair"
    assert any("recognise" in n for n in notes)


@pytest.mark.parametrize("live", [None, {}, {"provenance_ok": False}, {"provenance_ok": "yes"}])
def test_merge_without_provenance_counts_one_level_lower(live):
    level, notes = au.effective(load(GOOD), "dependency-update", "low", live)
    assert level == "repair"
    assert any("code owner" in n for n in notes)


def test_merge_counts_only_when_the_grant_names_a_code_owner():
    for owners in (["bob"], [], None, "alice"):
        live = {"provenance_ok": True, "owners": owners, "demotions": []}
        level, notes = au.effective(load(GOOD), "dependency-update", "low", live)
        assert level == "repair", owners
        assert any("code owner" in n for n in notes)
    live = {"provenance_ok": True, "owners": ["ALICE"], "demotions": []}
    assert au.effective(load(GOOD), "dependency-update", "low", live)[0] == "merge"


def demotion(**kw):
    record = {
        "class": "dependency-update",
        "tier": "low",
        "from": "merge",
        "to": "repair",
        "grant": "2026-12-03T10:15Z",
        "pr": 41,
    }
    record.update(kw)
    return record


def test_a_demotion_for_this_grant_lowers_the_level():
    live = {"provenance_ok": True, "owners": ["alice"], "demotions": [demotion()]}
    level, notes = au.effective(load(GOOD), "dependency-update", "low", live)
    assert level == "repair"
    assert any("#41" in n for n in notes)


def test_a_demotion_never_raises_a_level():
    # The medium grant is patch; a record that says "to repair" cannot lift it to repair.
    live = with_records(demotion(tier="medium", grant="2026-12-01"))
    level, _ = au.effective(load(GOOD), "dependency-update", "medium", live)
    assert level == "patch"


def test_two_demotions_take_the_lowest():
    live = with_records(demotion(), demotion(to="propose", pr=42))
    assert au.effective(load(GOOD), "dependency-update", "low", live)[0] == "propose"


def test_a_demotion_of_another_class_tier_or_grant_does_not_apply():
    others = (demotion(**{"class": "docs"}), demotion(tier="medium"), demotion(grant="2026-11-01"))
    for other in others:
        live = {"provenance_ok": True, "owners": ["alice"], "demotions": [other]}
        assert au.effective(load(GOOD), "dependency-update", "low", live)[0] == "merge"


def test_only_a_new_reviewed_grant_clears_a_demotion():
    regrant = GOOD.replace('approved_at: "2026-12-03T10:15Z"', 'approved_at: "2026-12-10T09:00Z"')
    live = {"provenance_ok": True, "owners": ["alice"], "demotions": [demotion()]}
    assert au.effective(load(regrant), "dependency-update", "low", live)[0] == "merge"


def test_an_unreadable_demotion_record_fails_closed_to_observe():
    live = with_records({"class": "dependency-update", "tier": "low"})
    level, _ = au.effective(load(GOOD), "dependency-update", "low", live)
    assert level == "observe"


# --- L1: an unreadable record is scoped to the class it names ------------------------------------


def test_an_unreadable_record_that_names_no_class_changes_nothing():
    live = with_records({"unreadable": "x"})
    assert au.effective(load(GOOD), "dependency-update", "low", live)[0] == "merge"
    assert au.effective(load(GOOD), "docs", "low", live)[0] == "repair"  # docs: never above repair


def test_an_unreadable_record_that_names_a_class_and_tier_floors_only_those():
    live = with_records({"unreadable": "demote ?", "class": "dependency-update", "tier": "low"})
    assert au.effective(load(GOOD), "dependency-update", "low", live)[0] == "observe"
    assert au.effective(load(GOOD), "dependency-update", "medium", live)[0] == "patch"
    assert au.effective(load(GOOD), "docs", "low", live)[0] == "repair"


def test_an_unreadable_record_that_names_only_a_class_floors_every_tier_of_that_class():
    live = with_records({"unreadable": "demote ?", "class": "dependency-update", "tier": None})
    assert au.effective(load(GOOD), "dependency-update", "low", live)[0] == "observe"
    assert au.effective(load(GOOD), "dependency-update", "medium", live)[0] == "observe"
    assert au.effective(load(GOOD), "docs", "low", live)[0] == "repair"


def test_an_unreadable_record_does_not_hide_a_readable_one():
    live = with_records({"unreadable": "x"}, demotion())
    assert au.effective(load(GOOD), "dependency-update", "low", live)[0] == "repair"


def test_the_lenient_reading_of_a_broken_record_names_a_class_only_when_it_is_known():
    assert au.scope_of_unreadable("demote dependency-update low ???") == (
        "dependency-update",
        "low",
    )
    assert au.scope_of_unreadable("demote dependency-update ???") == ("dependency-update", None)
    assert au.scope_of_unreadable("demote nonsense low merge->repair") == (None, None)
    assert au.scope_of_unreadable("cleared") == (None, None)
    assert au.scope_of_unreadable(None) == (None, None)


# --- the demotion record (a commit status description) -------------------------------------------


def test_a_demotion_record_round_trips_and_fits_a_status_description():
    text = au.format_demotion(demotion())
    assert len(text) <= 140
    assert au.parse_demotion(text) == demotion()


@pytest.mark.parametrize(
    "text",
    [
        "",
        "promote dependency-update low repair->merge grant=2026-12-03T10:15Z pr=#41",
        "demote dependency-update low repair->merge grant=2026-12-03T10:15Z pr=#41",
        "demote dependency-update low merge->merge grant=2026-12-03T10:15Z pr=#41",
        "demote nonsense low merge->repair grant=2026-12-03T10:15Z pr=#41",
        "demote dependency-update low merge->repair grant=2026-12-03T10:15Z pr=#41 extra",
        "demote dependency-update low merge->repair grant=x pr=#41",
    ],
)
def test_anything_but_a_well_formed_lowering_record_is_unreadable(text):
    assert au.parse_demotion(text) is None


# --- the floor: what never merges, whatever the file says -----------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "AGENTS.md",
        "CLAUDE.md",
        "REVIEW.md",
        ".claude/settings.json",
        "factory/prompts/reviewer.md",
        "docs/lessons-learned.md",
        "factory/autonomy.yaml",
        "factory/merge-policy.json",
        "factory/merge_policy.py",
        ".github/workflows/dependency-update.yml",
        ".github/CODEOWNERS",
        "sandbox/sandbox.sh",
        "pyproject.toml",
        "Dockerfile",
        "app/metrics.py",
        "tests/conftest.py",
    ],
)
def test_instructions_policy_and_protected_paths_never_merge(path):
    for klass in ("dependency-update", "docs"):
        assert au.never_merge([path], klass, "low"), (path, klass)
        assert au.never_merge(["uv.lock", path], klass, "low"), (path, klass)


def test_the_lock_file_is_the_one_protected_path_a_recognised_dependency_update_may_touch():
    assert au.never_merge(["uv.lock"], "dependency-update", "low") == []
    assert au.never_merge(["uv.lock"], "docs", "low")
    assert au.never_merge(["sub/uv.lock"], "dependency-update", "low")
    assert au.never_merge(["UV.LOCK"], "dependency-update", "low")


def test_high_tier_or_unknown_paths_never_merge():
    assert au.never_merge(["uv.lock"], "dependency-update", "high")
    assert au.never_merge([], "dependency-update", "low")
    assert au.never_merge(None, "dependency-update", "low")
    assert au.never_merge([""], "docs", "low")


def test_an_ordinary_low_change_is_not_floored():
    assert au.never_merge(["docs/guide.md"], "docs", "low") == []


# --- parameters: sampling and the window ----------------------------------------------------------


@pytest.mark.parametrize(
    "value,expected",
    [("", 5), (None, 5), ("5", 5), ("2", 2), ("1", 1), ("0", 1), ("-3", 1), ("x", 1), ("1000", 1)],
)
def test_audit_every_defaults_to_five_and_an_invalid_value_samples_everything(value, expected):
    assert au.audit_every(value) == expected


@pytest.mark.parametrize("n", [1, 2, 5])
def test_exactly_one_merge_in_n_is_sampled_and_it_is_always_the_same_one(n):
    picked = [k for k in range(1, 21) if au.sample_due(k, n)]
    assert len(picked) == 20 // n
    assert picked == [k for k in range(1, 21) if k % n == 0]
    assert not au.sample_due(0, n)


@pytest.mark.parametrize(
    "value,seconds",
    [
        ("", 7 * 86400),
        (None, 7 * 86400),
        ("7d", 7 * 86400),
        ("15m", 900),
        ("2h", 7200),
        ("0m", 7 * 86400),
        ("15", 7 * 86400),
        ("-5m", 7 * 86400),
        ("1y", 7 * 86400),
    ],
)
def test_the_window_defaults_to_seven_days_and_an_invalid_value_uses_the_default(value, seconds):
    assert au.window_seconds(value) == seconds


# --- promotion: a reviewed pull request edits exactly one grant -----------------------------------


def test_promote_raises_one_grant_and_rewrites_only_its_lines():
    text = GOOD.replace("level: merge\n      reason: \"Lock", "level: patch\n      reason: \"Lock")
    new = au.promote_text(
        text, "dependency-update", "low", "merge", "Patch bumps passed every gate for a month.",
        "bob", "2026-12-04T08:00Z",
    )
    grants = load(new)
    assert grants.errors == []
    g = grants.get("dependency-update", "low")
    assert (g.level, g.approved_by, g.approved_at) == ("merge", "bob", "2026-12-04T08:00Z")
    assert g.reason == "Patch bumps passed every gate for a month."
    old_lines, new_lines = text.splitlines(), new.splitlines()
    assert len(old_lines) == len(new_lines)
    changed = [i for i, (a, b) in enumerate(zip(old_lines, new_lines, strict=True)) if a != b]
    # Lines 6 to 9 (index 5 to 8) are the dependency-update/low grant; nothing else moved.
    assert changed and set(changed) <= {5, 6, 7, 8}
    assert "# a comment" in new


@pytest.mark.parametrize(
    "klass,tier,level,why",
    [
        ("dependency-update", "low", "merge", "not higher"),  # already merge in GOOD
        ("dependency-update", "medium", "propose", "not higher"),
        ("nonsense", "low", "merge", "class"),
        ("docs", "medium", "merge", "no grant"),
        ("dependency-update", "medium", "autopilot", "level"),
    ],
)
def test_promote_refuses_what_is_not_a_promotion(klass, tier, level, why):
    with pytest.raises(ValueError, match=why):
        au.promote_text(
            GOOD, klass, tier, level, "A reason that is long enough.", "bob", "2026-12-04"
        )


def test_promote_refuses_a_reason_that_would_break_the_file():
    with pytest.raises(ValueError, match="reason"):
        au.promote_text(
            GOOD, "dependency-update", "medium", "merge", 'say "hi"\nx', "bob", "2026-12-04"
        )


# --- command line --------------------------------------------------------------------------------


def test_level_prints_the_grant_it_used_so_a_merge_can_be_recorded_against_it(tmp_path, capsys):
    import json

    (tmp_path / "a.yaml").write_text(GOOD)
    (tmp_path / "live.json").write_text(json.dumps(LIVE_OK))
    argv = ["level", "--file", str(tmp_path / "a.yaml"), "--live", str(tmp_path / "live.json"),
            "--class", "dependency-update", "--tier", "low"]  # fmt: skip
    assert au.main(argv) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["effective"] == "merge" and out["approved_at"] == "2026-12-03T10:15Z"
    assert au.main(argv[:5] + ["--class", "docs", "--tier", "medium"]) == 0
    assert json.loads(capsys.readouterr().out)["approved_at"] is None


def test_check_fails_on_any_error(tmp_path, capsys):
    (tmp_path / "a.yaml").write_text(GOOD.replace("level: patch", "level: autopilot"))
    assert au.main(["check", "--file", str(tmp_path / "a.yaml")]) == 1
    assert "FAILED" in capsys.readouterr().out
    assert au.main(["check", "--file", str(SHIPPED)]) == 0


# --- grant: a reviewed pull request sets one grant to any valid level -----------------------------
# `promote` only raises. After a demotion the file still says merge (the record is outside it), and
# a person who wants a lower level has nothing to raise. `grant` writes any valid level, so a
# single-maintainer repository, where only a pull request the factory's bot opened can be approved,
# can still lower a grant or write a fresh one after a demotion.

GRANT_REASON = "Reviewed again after the revert; the bump was a one-off."
DEMOTED = {
    "class": "dependency-update", "tier": "low", "from": "merge", "to": "repair",
    "grant": "2026-12-03T10:15Z", "pr": 41,
}  # fmt: skip


def granted_by_file(text, klass="dependency-update", tier="low"):
    g = load(text).get(klass, tier)
    return (g.level, g.approved_by, g.approved_at, g.reason)


def test_grant_can_lower_a_level():
    new = au.grant_text(
        GOOD, "dependency-update", "low", "patch", GRANT_REASON, "bob", "2026-12-04T08:00Z"
    )
    assert granted_by_file(new) == ("patch", "bob", "2026-12-04T08:00Z", GRANT_REASON)


def test_grant_can_write_the_same_level_again_with_a_new_date():
    new = au.grant_text(
        GOOD, "dependency-update", "low", "merge", GRANT_REASON, "bob", "2026-12-04T08:00Z"
    )
    assert granted_by_file(new) == ("merge", "bob", "2026-12-04T08:00Z", GRANT_REASON)


def test_grant_can_raise_a_level_like_promote():
    new = au.grant_text(
        GOOD, "dependency-update", "medium", "merge", GRANT_REASON, "bob", "2026-12-04T08:00Z"
    )
    assert granted_by_file(new, tier="medium")[0] == "merge"


def test_grant_rewrites_only_that_grants_lines():
    new = au.grant_text(
        GOOD, "dependency-update", "low", "repair", GRANT_REASON, "bob", "2026-12-04T08:00Z"
    )
    old_lines, new_lines = GOOD.splitlines(), new.splitlines()
    assert len(old_lines) == len(new_lines)
    changed = [i for i, (a, b) in enumerate(zip(old_lines, new_lines, strict=True)) if a != b]
    assert changed and set(changed) <= {5, 6, 7, 8}
    assert "# a comment" in new and granted_by_file(new, tier="medium")[0] == "patch"


def test_a_grant_with_the_date_the_grant_already_has_cannot_clear_a_demotion():
    # The record names the grant by its approved_at; the same date would still be the same grant.
    with pytest.raises(ValueError, match="date"):
        au.grant_text(
            GOOD, "dependency-update", "low", "merge", GRANT_REASON, "bob", "2026-12-03T10:15Z"
        )


@pytest.mark.parametrize(
    "klass,tier,level,why",
    [
        ("nonsense", "low", "merge", "class"),
        ("dependency-update", "extreme", "merge", "tier"),
        ("docs", "medium", "patch", "no grant"),
        ("dependency-update", "low", "autopilot", "level"),
        ("docs", "low", "merge", "recognise"),  # a class that can never reach merge
    ],
)
def test_grant_refuses_what_the_loader_would_not_accept(klass, tier, level, why):
    with pytest.raises(ValueError, match=why):
        au.grant_text(GOOD, klass, tier, level, GRANT_REASON, "bob", "2026-12-04T08:00Z")


def test_grant_lets_a_class_that_cannot_merge_be_set_to_repair_or_lower():
    new = au.grant_text(GOOD, "docs", "low", "repair", GRANT_REASON, "bob", "2026-12-04T08:00Z")
    assert granted_by_file(new, "docs")[0] == "repair"


@pytest.mark.parametrize(
    "reason",
    [
        "too short",
        'a "quoted" reason that is long enough',
        "a reason with a backslash \\ that is long enough",
        "two lines\nthat are long enough to pass",
        "a reason that mentions @someone for a long while",
        "a reason with a $(command) inside it, long enough",
        "a reason with a `backtick` inside it, long enough",
        "x" * 201,
        "a reason with a tab\tin it that is long enough",
    ],
)
def test_grant_bounds_the_reason(reason):
    with pytest.raises(ValueError, match="reason"):
        au.grant_text(GOOD, "dependency-update", "low", "patch", reason, "bob", "2026-12-04")


@pytest.mark.parametrize("by", ["", "bob smith", "bob\n", "-bob", "a" * 40, "[bot]"])
def test_grant_names_one_login(by):
    with pytest.raises(ValueError, match="approved_by"):
        au.grant_text(GOOD, "dependency-update", "low", "patch", GRANT_REASON, by, "2026-12-04")


def test_grant_refuses_a_file_that_has_errors():
    with pytest.raises(ValueError, match="errors"):
        au.grant_text(
            GOOD.replace("level: patch", "level: autopilot"),
            "dependency-update", "low", "patch", GRANT_REASON, "bob", "2026-12-04",
        )  # fmt: skip


def test_promote_still_refuses_a_level_that_is_not_higher():
    with pytest.raises(ValueError, match="not higher"):
        au.promote_text(
            GOOD, "dependency-update", "low", "patch", GRANT_REASON, "bob", "2026-12-04"
        )


def test_the_grant_command_writes_the_file_and_the_file_checks(tmp_path, capsys):
    f = tmp_path / "a.yaml"
    f.write_text(GOOD)
    argv = ["grant", "--file", str(f), "--class", "dependency-update", "--tier", "low",
            "--level", "patch", "--reason", GRANT_REASON, "--by", "bob",
            "--at", "2026-12-04T08:00Z"]  # fmt: skip
    assert au.main(argv) == 0
    assert granted_by_file(f.read_text())[:3] == ("patch", "bob", "2026-12-04T08:00Z")
    assert au.main(["check", "--file", str(f)]) == 0
    again = [*argv[:-1], "2026-12-05T08:00Z"]
    assert au.main(again) == 0  # a new date is fine
    assert au.main(again) == 1  # the date the file now has is not
    assert "date" in capsys.readouterr().err


def test_a_regrant_at_the_same_level_after_a_demotion_clears_the_floor(tmp_path):
    # The case the workflow produces on a single-maintainer repository: the file says merge, the
    # record (outside the file) says repair, the pull request the bot opened is approved by the
    # one code owner. The new grant has a new approved_at, so the record no longer names it.
    f = tmp_path / "a.yaml"
    f.write_text(GOOD)
    live = {"provenance_ok": True, "owners": ["bob"], "demotions": [DEMOTED]}
    before = au.effective(load(GOOD), "dependency-update", "low", {**live, "owners": ["alice"]})
    assert before[0] == "repair"
    argv = ["grant", "--file", str(f), "--class", "dependency-update", "--tier", "low",
            "--level", "merge", "--reason", GRANT_REASON, "--by", "bob",
            "--at", "2026-12-04T08:00Z"]  # fmt: skip
    assert au.main(argv) == 0
    level, notes = au.effective(load(f.read_text()), "dependency-update", "low", live)
    assert level == "merge" and not notes


def test_the_same_file_without_a_new_grant_stays_demoted():
    live = {"provenance_ok": True, "owners": ["alice"], "demotions": [DEMOTED]}
    assert au.effective(load(GOOD), "dependency-update", "low", live)[0] == "repair"


def test_a_regrant_whose_approver_is_not_the_named_owner_still_floors_to_repair(tmp_path):
    f = tmp_path / "a.yaml"
    f.write_text(GOOD)
    argv = ["grant", "--file", str(f), "--class", "dependency-update", "--tier", "low",
            "--level", "merge", "--reason", GRANT_REASON, "--by", "mallory",
            "--at", "2026-12-04T08:00Z"]  # fmt: skip
    assert au.main(argv) == 0
    live = {"provenance_ok": True, "owners": ["alice"], "demotions": [DEMOTED]}
    assert au.effective(load(f.read_text()), "dependency-update", "low", live)[0] == "repair"


def test_a_lowered_grant_is_never_raised_by_an_older_record():
    new = au.grant_text(
        GOOD, "dependency-update", "low", "patch", GRANT_REASON, "bob", "2026-12-04T08:00Z"
    )
    live = {"provenance_ok": True, "owners": ["bob"], "demotions": [DEMOTED]}
    assert au.effective(load(new), "dependency-update", "low", live)[0] == "patch"
