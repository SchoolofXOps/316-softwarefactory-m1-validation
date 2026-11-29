"""risk.py: the tier of a change, from the paths it touches and nothing else.

Three tiers. low: documentation. medium: application logic and tests. high: database migrations (a
schema change is hard to undo), the files that make the factory work (workflows, factory scripts,
the harness, dependencies, ownership) and anything this table does not know. A person's label can
raise the tier, never lower it.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import diffparse  # noqa: E402
import risk  # noqa: E402


@pytest.mark.parametrize(
    "path,tier",
    [
        ("docs/api.md", "low"),
        ("docs/decisions/0001-x.md", "low"),
        ("README.md", "low"),
        ("specs/last-seat.md", "low"),
        ("docs/diagram.png", "low"),
        ("app/bookings.py", "medium"),
        ("app/templates/index.html", "medium"),
        ("tests/test_bookings.py", "medium"),
        ("migrations/0002_add_x.sql", "high"),
        ("migrations/0003_drop_y.sql", "high"),
        ("docs/run.py", "medium"),
        ("docs/hook.sh", "medium"),
        (".github/workflows/implementer.yml", "high"),
        (".github/CODEOWNERS", "high"),
        (".claude/settings.json", "high"),
        ("factory/merge_policy.py", "high"),
        ("AGENTS.md", "high"),
        ("CLAUDE.md", "high"),
        ("REVIEW.md", "high"),
        ("CODEOWNERS", "high"),
        ("pyproject.toml", "high"),
        ("uv.lock", "high"),
        ("Dockerfile", "high"),
        ("compose.yaml", "high"),
        ("scripts/deploy.sh", "high"),
        ("something-new/file.txt", "high"),
        ("Docs/api.md", "high"),
        ("NOTES.txt", "high"),
    ],
)
def test_path_tiers(path, tier):
    assert risk.classify_path(path) == tier


@pytest.mark.parametrize(
    "path",
    [
        "../docs/x.md",
        "docs/../.github/workflows/a.yml",
        "/docs/x.md",
        "docs\\x.md",
        "",
        "./.github/a",
    ],
)
def test_a_path_that_escapes_or_hides_what_it_is_is_high(path):
    assert risk.classify_path(path) == "high"


def test_the_tier_of_a_change_is_the_highest_file():
    files = diffparse.parse(
        "diff --git a/docs/a.md b/docs/a.md\n--- a/docs/a.md\n+++ b/docs/a.md\n@@ -1,1 +1,1 @@\n-a\n+b\n"  # noqa: E501
        "diff --git a/.github/workflows/x.yml b/.github/workflows/x.yml\n"
        "--- a/.github/workflows/x.yml\n+++ b/.github/workflows/x.yml\n@@ -1,1 +1,1 @@\n-a\n+b\n"
    )
    out = risk.classify_files(files)
    assert out["tier"] == "high"
    assert out["by_file"] == {"docs/a.md": "low", ".github/workflows/x.yml": "high"}


def test_both_ends_of_a_rename_count():
    files = diffparse.parse(
        "diff --git a/factory/x.py b/docs/x.md\nsimilarity index 90%\nrename from factory/x.py\n"
        "rename to docs/x.md\n"
    )
    assert risk.classify_files(files)["tier"] == "high"


def test_a_docs_only_change_is_low_and_changes_no_behaviour():
    files = diffparse.parse(
        "diff --git a/docs/a.md b/docs/a.md\n--- a/docs/a.md\n+++ b/docs/a.md\n@@ -1,1 +1,1 @@\n-a\n+b\n"  # noqa: E501
    )
    out = risk.classify_files(files)
    assert out["tier"] == "low" and out["behavior_changed"] is False


def test_app_and_migrations_change_behaviour_tests_alone_do_not():
    assert risk.behavior_changed(["app/x.py"]) is True
    assert risk.behavior_changed(["migrations/0003_a.sql"]) is True
    assert risk.behavior_changed(["tests/test_x.py", "docs/a.md"]) is False


def test_a_migration_is_high_whatever_else_is_in_the_change():
    files = diffparse.parse(
        "diff --git a/migrations/0003_a.sql b/migrations/0003_a.sql\n"
        "--- a/migrations/0003_a.sql\n+++ b/migrations/0003_a.sql\n@@ -1,1 +1,1 @@\n-a\n+b\n"
        "diff --git a/docs/a.md b/docs/a.md\n"
        "--- a/docs/a.md\n+++ b/docs/a.md\n@@ -1,1 +1,1 @@\n-a\n+b\n"
    )
    out = risk.classify_files(files)
    assert out["tier"] == "high" and out["behavior_changed"] is True


def test_an_empty_change_is_high_because_nothing_is_known():
    assert risk.classify_files([])["tier"] == "high"


@pytest.mark.parametrize(
    "tier,labels,expected",
    [
        ("low", [], "low"),
        ("low", ["risk:medium"], "medium"),
        ("low", ["risk:high"], "high"),
        ("high", ["risk:low"], "high"),
        ("medium", ["risk:low"], "medium"),
        ("low", ["risk:low", "risk:high"], "high"),
        ("low", ["risk:extreme"], "high"),
        ("low", ["Risk:Medium"], "medium"),
        ("low", ["risky"], "low"),
        ("low", ["bug", "needs-human"], "low"),
    ],
)
def test_a_label_can_raise_the_tier_and_never_lower_it(tier, labels, expected):
    assert risk.effective_tier(tier, labels) == expected


def test_an_unknown_path_tier_is_not_trusted():
    assert risk.effective_tier("weird", []) == "high"
