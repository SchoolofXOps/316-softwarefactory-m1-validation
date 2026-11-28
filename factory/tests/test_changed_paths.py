"""Tests for factory/changed_paths.py: the path allowlist applied to the agent's diff.

The allowlist is a policy for what an unattended run may change on its own:
  app/, docs/     any change
  tests/          new files only (existing tests are the contract), never tests/known_bugs/
  migrations/     new numbered files only (applied migrations are history)
  everything else is a person's change, including .github/, .claude/, factory/.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "changed_paths.py"
sys.path.insert(0, str(SCRIPT.parent))

import changed_paths  # noqa: E402

EXISTING = {"migrations/0001_initial.sql", "migrations/README.md", "tests/test_bookings.py"}


def verdict(*entries):
    """entries are (status, path) or (status, path, original_path)."""
    return changed_paths.evaluate(list(entries), existing=EXISTING)


def bad_paths(result):
    return {v["path"] for v in result["violations"]}


@pytest.mark.parametrize(
    "entry",
    [
        ("M", "app/bookings.py"),
        ("A", "app/new_module.py"),
        ("D", "app/old.py"),
        ("M", "docs/architecture.md"),
        ("A", "tests/test_new_thing.py"),
        ("A", "tests/sub/test_deeper.py"),
        ("A", "migrations/0002_add_note.sql"),
    ],
)
def test_allowed_changes_pass(entry):
    result = verdict(entry)
    assert result["ok"] is True, result
    assert result["violations"] == []


@pytest.mark.parametrize(
    "entry",
    [
        ("M", ".github/workflows/implementer.yml"),
        ("A", ".github/workflows/extra.yml"),
        ("M", ".claude/settings.json"),
        ("M", "factory/hooks/protect-paths.py"),
        ("A", "factory/new_helper.py"),
        ("M", "AGENTS.md"),
        ("M", "CLAUDE.md"),
        ("M", "pyproject.toml"),
        ("M", "uv.lock"),
        ("M", "Dockerfile"),
        ("M", "scripts/reproduce_last_seat.py"),
        ("A", "README.md"),
        ("A", "somewhere/else.txt"),
    ],
)
def test_everything_outside_the_allowlist_is_refused(entry):
    result = verdict(entry)
    assert result["ok"] is False
    assert bad_paths(result) == {entry[1]}


def test_existing_tests_are_the_contract():
    assert bad_paths(verdict(("M", "tests/test_bookings.py"))) == {"tests/test_bookings.py"}
    assert bad_paths(verdict(("D", "tests/test_bookings.py"))) == {"tests/test_bookings.py"}


def test_the_known_bug_tests_are_frozen_even_for_new_files():
    assert bad_paths(verdict(("M", "tests/known_bugs/test_last_seat.py")))
    assert bad_paths(verdict(("A", "tests/known_bugs/test_other.py")))
    assert bad_paths(verdict(("D", "tests/known_bugs/test_last_seat.py")))


def test_applied_migrations_are_never_changed():
    for status in "MD":
        assert bad_paths(verdict((status, "migrations/0001_initial.sql")))
    assert bad_paths(verdict(("M", "migrations/README.md")))


def test_a_new_migration_must_be_numbered_and_unused():
    assert verdict(("A", "migrations/0002_add_note.sql"))["ok"]
    assert not verdict(("A", "migrations/add_note.sql"))["ok"]
    assert not verdict(("A", "migrations/2_add_note.sql"))["ok"]
    assert not verdict(("A", "migrations/0002_Add Note.sql"))["ok"]
    # 0001 is taken by an existing file with another name
    assert not verdict(("A", "migrations/0001_other.sql"))["ok"]


def test_a_rename_is_judged_at_both_ends():
    ok = verdict(("R", "app/b.py", "app/a.py"))
    assert ok["ok"]
    out = verdict(("R", "app/b.py", "factory/a.py"))
    assert bad_paths(out) == {"factory/a.py"}
    into = verdict(("R", "factory/b.py", "app/a.py"))
    assert bad_paths(into) == {"factory/b.py"}


def test_path_tricks_do_not_help():
    assert not verdict(("M", "app/../.github/workflows/implementer.yml"))["ok"]
    assert not verdict(("A", "/etc/passwd"))["ok"]
    assert not verdict(("A", "app/../../outside.py"))["ok"]
    assert not verdict(("M", "./factory/hooks/protect-paths.py"))["ok"]
    assert not verdict(("A", "App/bookings.py"))["ok"]


def test_unmerged_or_unknown_status_is_refused():
    assert not verdict(("U", "app/x.py"))["ok"]
    assert not verdict(("X", "app/x.py"))["ok"]


def test_each_violation_says_why_and_what_to_do():
    result = verdict(("M", "factory/hooks/protect-paths.py"))
    violation = result["violations"][0]
    assert "factory/" in violation["reason"]
    assert "person" in violation["reason"]


def test_parse_porcelain_z_handles_renames_untracked_and_spaces():
    raw = (
        b" M app/bookings.py\0"
        b"?? tests/test_new.py\0"
        b"R  app/b.py\0app/a.py\0"
        b" D docs/old.md\0"
        b"A  app/with space.py\0"
    )
    entries = changed_paths.parse_porcelain_z(raw)
    assert entries == [
        ("M", "app/bookings.py"),
        ("A", "tests/test_new.py"),
        ("R", "app/b.py", "app/a.py"),
        ("D", "docs/old.md"),
        ("A", "app/with space.py"),
    ]


def test_empty_diff_is_ok_but_says_nothing_changed():
    result = changed_paths.evaluate([], existing=EXISTING)
    assert result["ok"] is True
    assert result["changed"] == []


# --- against a real git repository ----------------------------------------------------------


def git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.email", "t@example.com")
    git(tmp_path, "config", "user.name", "t")
    for rel in ["app/main.py", "tests/test_a.py", "migrations/0001_initial.sql", "factory/x.py"]:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x = 1\n")
    (tmp_path / ".gitignore").write_text(".factory-run/\n__pycache__/\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "base")
    return tmp_path


def run_cli(repo):
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--repo", str(repo)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_cli_clean_tree_ok(repo):
    result = run_cli(repo)
    assert result.returncode == 0
    assert json.loads(result.stdout)["ok"] is True


def test_cli_sees_untracked_new_files_and_ignores_ignored_ones(repo):
    (repo / "tests/test_new.py").write_text("def test_x(): pass\n")
    (repo / ".factory-run").mkdir()
    (repo / ".factory-run/ticket.md").write_text("ticket")
    result = run_cli(repo)
    out = json.loads(result.stdout)
    assert result.returncode == 0, out
    assert out["changed"] == ["tests/test_new.py"]


def test_cli_accepts_a_new_test_that_is_already_staged(repo):
    # The publish job applies the patch with `git apply --index`, so new files are staged.
    (repo / "tests/test_new.py").write_text("def test_x(): pass\n")
    git(repo, "add", "tests/test_new.py")
    result = run_cli(repo)
    assert result.returncode == 0, result.stdout


def test_cli_still_refuses_a_staged_change_to_an_existing_test(repo):
    (repo / "tests/test_a.py").write_text("x = 2\n")
    git(repo, "add", "tests/test_a.py")
    assert run_cli(repo).returncode == 1


def test_cli_refuses_an_edited_control_and_names_it(repo):
    (repo / "factory/x.py").write_text("x = 2\n")
    (repo / "app/main.py").write_text("x = 2\n")
    result = run_cli(repo)
    out = json.loads(result.stdout)
    assert result.returncode == 1
    assert [v["path"] for v in out["violations"]] == ["factory/x.py"]


def test_cli_refuses_an_edited_applied_migration(repo):
    (repo / "migrations/0001_initial.sql").write_text("changed\n")
    assert run_cli(repo).returncode == 1


def test_cli_accepts_a_new_migration(repo):
    (repo / "migrations/0002_note.sql").write_text("ALTER TABLE t ADD n TEXT;\n")
    assert run_cli(repo).returncode == 0


def test_cli_outside_a_repository_is_a_usage_error(tmp_path):
    result = run_cli(tmp_path)
    assert result.returncode == 2
