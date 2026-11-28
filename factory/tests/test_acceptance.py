"""Tests for factory/acceptance.py: how a ticket names its acceptance check safely.

A ticket never supplies a command. A maintainer puts a label `check:<name>` on the issue, and the
name must be one of the entries in ALLOWLIST. Text from the issue is never executed.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "acceptance.py"
sys.path.insert(0, str(SCRIPT.parent))

import acceptance  # noqa: E402


def test_no_check_label_means_no_extra_check():
    assert acceptance.select(["factory:ready", "bug"]) == {"name": None, "error": None}


def test_one_known_label_selects_its_check():
    assert acceptance.select(["factory:ready", "check:known-bug"]) == {
        "name": "known-bug",
        "error": None,
    }


def test_an_unknown_name_is_an_error_not_a_guess():
    result = acceptance.select(["check:rm-rf-everything"])
    assert result["name"] is None
    assert "not one of" in result["error"]
    assert "known-bug" in result["error"]


def test_two_check_labels_are_an_error():
    result = acceptance.select(["check:known-bug", "check:initial-migration-note"])
    assert result["name"] is None
    assert "one" in result["error"]


def test_the_label_must_match_exactly():
    assert acceptance.select(["Check:known-bug"])["name"] is None
    assert acceptance.select(["check: known-bug"])["error"] is not None
    assert acceptance.select(["check:known-bug "])["error"] is not None


def test_every_command_runs_through_uv_and_is_a_list_of_words():
    for name, commands in acceptance.ALLOWLIST.items():
        assert commands, name
        for argv in commands:
            assert isinstance(argv, list) and all(isinstance(w, str) for w in argv)
            assert argv[:2] == ["uv", "run"], (name, argv)


def test_the_last_seat_check_runs_the_known_bug_test_and_the_reproduce_script_three_times():
    commands = acceptance.commands("known-bug")
    assert commands[0] == ["uv", "run", "pytest", "tests/known_bugs", "-q"]
    reproduce = ["uv", "run", "python", "scripts/reproduce_last_seat.py"]
    assert commands.count(reproduce) == 3


def test_unknown_name_has_no_commands():
    with pytest.raises(KeyError):
        acceptance.commands("nope")


# --- the one custom check -------------------------------------------------------------------

AUDIT_WITH_NOTE = """CREATE TABLE audit_log (
    id INTEGER PRIMARY KEY,
    event TEXT NOT NULL,
    note TEXT,
    created_at TEXT
);
CREATE TABLE bookings (id INTEGER PRIMARY KEY, note TEXT);
"""

AUDIT_WITHOUT_NOTE = """CREATE TABLE audit_log (
    id INTEGER PRIMARY KEY,
    event TEXT NOT NULL
);
CREATE TABLE bookings (id INTEGER PRIMARY KEY, note TEXT);
"""


def make_repo(tmp_path, sql):
    (tmp_path / "migrations").mkdir()
    (tmp_path / "migrations" / "0001_initial.sql").write_text(sql)
    return tmp_path


def test_initial_migration_check_passes_when_audit_log_has_note(tmp_path):
    ok, message = acceptance.check_initial_migration_note(make_repo(tmp_path, AUDIT_WITH_NOTE))
    assert ok, message


def test_initial_migration_check_fails_when_only_another_table_has_note(tmp_path):
    ok, message = acceptance.check_initial_migration_note(
        make_repo(tmp_path, AUDIT_WITHOUT_NOTE)
    )
    assert not ok
    assert "audit_log" in message and "0001_initial.sql" in message


def test_a_new_migration_does_not_satisfy_the_check(tmp_path):
    make_repo(tmp_path, AUDIT_WITHOUT_NOTE)
    (tmp_path / "migrations" / "0002_note.sql").write_text("ALTER TABLE audit_log ADD note TEXT;")
    ok, _ = acceptance.check_initial_migration_note(tmp_path)
    assert not ok


def test_initial_migration_check_fails_when_the_file_is_missing(tmp_path):
    ok, message = acceptance.check_initial_migration_note(tmp_path)
    assert not ok
    assert "0001_initial.sql" in message


# --- command line ---------------------------------------------------------------------------


def run_cli(*args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], capture_output=True, text=True, check=False
    )


def test_cli_select_prints_the_name_and_exits_zero():
    result = run_cli("select", "--labels-json", '["check:known-bug"]')
    assert result.returncode == 0
    assert json.loads(result.stdout) == {"name": "known-bug", "error": None}


def test_cli_select_exits_one_on_error():
    result = run_cli("select", "--labels-json", '["check:nope"]')
    assert result.returncode == 1
    assert json.loads(result.stdout)["error"]


def test_cli_commands_prints_json_argv_lists():
    result = run_cli("commands", "known-bug")
    assert result.returncode == 0
    assert json.loads(result.stdout)[0][:2] == ["uv", "run"]


def test_cli_commands_unknown_is_a_usage_error():
    assert run_cli("commands", "nope").returncode == 2


def test_cli_builtin_runs_the_custom_check(tmp_path):
    make_repo(tmp_path, AUDIT_WITHOUT_NOTE)
    result = run_cli("builtin", "initial-migration-note", "--repo", str(tmp_path))
    assert result.returncode == 1
    assert "audit_log" in result.stdout
