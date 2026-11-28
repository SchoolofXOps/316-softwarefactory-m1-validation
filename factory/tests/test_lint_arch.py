"""Tests for factory/lint_arch.py, the architecture lint.

The violating samples live here, not in the application: the application must stay clean.
"""

import subprocess
import sys
from pathlib import Path

import pytest

FACTORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FACTORY))

import lint_arch  # noqa: E402

LINT = FACTORY / "lint_arch.py"


def rules(path, source):
    return [v.rule for v in lint_arch.lint_source(path, source)]


# --- the rules, one sample each ----------------------------------------------------------------

ROUTE_WITH_A_WRITE = '''
async def cancel(booking_id: int):
    await db.execute("UPDATE bookings SET status = 'cancelled' WHERE id = ?", booking_id)
'''

ROUTE_WITH_A_READ = '''
async def list_things():
    return await db.fetch_all("SELECT * FROM workshops")
'''

BOOKINGS_WITH_A_WRITE = '''
async def cancel_booking(db, booking_id):
    await db.execute("UPDATE bookings SET status = 'cancelled' WHERE id = ?", booking_id)
'''


def test_a_write_call_in_a_route_module_is_a_violation():
    found = lint_arch.lint_source("app/main.py", ROUTE_WITH_A_WRITE)
    assert [(v.rule, v.line) for v in found if v.rule == "write-outside-bookings"] == [
        ("write-outside-bookings", 3)
    ]


def test_write_sql_text_in_a_route_module_is_a_violation_even_without_a_call():
    source = 'CANCEL_SQL = "UPDATE bookings SET status = \'cancelled\' WHERE id = ?"\n'
    assert rules("app/main.py", source) == ["write-outside-bookings"]


def test_reads_in_route_modules_are_fine():
    assert rules("app/main.py", ROUTE_WITH_A_READ) == []


def test_writes_in_the_bookings_module_are_fine():
    assert rules("app/bookings.py", BOOKINGS_WITH_A_WRITE) == []


def test_the_db_module_may_hold_schema_and_seed_writes():
    source = 'SEED = "INSERT INTO users VALUES (?, ?, ?)"\n'
    assert rules("app/db.py", source) == []


def test_a_docstring_that_mentions_sql_is_not_sql():
    source = '"""We never DELETE FROM bookings here; see bookings.py."""\n'
    assert rules("app/main.py", source) == []


def test_importing_sqlite3_outside_the_db_module_is_a_violation():
    assert rules("app/main.py", "import sqlite3\n") == ["sqlite-outside-db"]
    assert rules("app/bookings.py", "from sqlite3 import connect\n") == ["sqlite-outside-db"]
    assert rules("app/db.py", "import sqlite3\n") == []


def test_files_outside_the_app_folder_are_not_checked():
    assert rules("scripts/tool.py", ROUTE_WITH_A_WRITE) == []
    assert rules("tests/test_x.py", "import sqlite3\n") == []


def test_a_file_that_does_not_parse_is_reported_not_crashed():
    assert rules("app/main.py", "def broken(:\n") == ["syntax-error"]


# --- the message is written for an agent -------------------------------------------------------


def test_the_message_says_what_to_do_instead_and_why():
    (v,) = [
        v for v in lint_arch.lint_source("app/main.py", ROUTE_WITH_A_WRITE)
        if v.rule == "write-outside-bookings"
    ]
    text = v.format()
    assert text.startswith("app/main.py:3 write-outside-bookings")
    assert "app/bookings.py" in text  # where the code belongs
    assert "route" in text.lower()  # what the route should do instead
    assert "audit" in text.lower() or "rules" in text.lower()  # why


# --- the command ---------------------------------------------------------------------------------


def run_lint(*args, cwd):
    return subprocess.run(
        [sys.executable, str(LINT), *args], capture_output=True, text=True, cwd=cwd
    )


def test_the_command_exits_1_and_prints_every_violation(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "main.py").write_text(ROUTE_WITH_A_WRITE + "\nimport sqlite3\n")
    result = run_lint("app", cwd=tmp_path)
    assert result.returncode == 1
    assert "app/main.py:3 write-outside-bookings" in result.stdout
    assert "app/main.py:5 sqlite-outside-db" in result.stdout


def test_the_command_exits_0_and_says_so_when_clean(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "main.py").write_text(ROUTE_WITH_A_READ)
    result = run_lint("app", cwd=tmp_path)
    assert result.returncode == 0
    assert "ok" in result.stdout.lower()


def test_the_command_exits_2_for_a_missing_folder(tmp_path):
    assert run_lint("nowhere", cwd=tmp_path).returncode == 2


def _application():
    here = Path(__file__).resolve()
    for candidate in (
        Path.cwd() / "app",
        here.parents[2] / "app",
        here.parents[3] / "courseflow-factory" / "app",
    ):
        if (candidate / "main.py").exists():
            return candidate
    return None


def test_the_current_application_passes():
    app = _application()
    if app is None:
        pytest.skip("run this from the root of your repository")
    result = run_lint(str(app), cwd=app.parent)
    assert result.returncode == 0, result.stdout
