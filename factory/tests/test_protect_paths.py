"""Tests for factory/hooks/protect-paths.py, the PreToolUse hook that keeps applied migrations
as history.

The hook is a script that reads one JSON object on stdin and answers with an exit code, so the
tests run it as a script, the way Claude Code does. The recorded inputs in tests/fixtures/ are
real ones captured from a headless run; the tests change only the paths in them.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[1] / "hooks" / "protect-paths.py"
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def project(tmp_path):
    """A project with one applied migration, the way a learner's repository looks."""
    folder = tmp_path / "migrations"
    folder.mkdir()
    (folder / "0001_initial.sql").write_text("CREATE TABLE t (id INTEGER);\n")
    (folder / "README.md").write_text("Numbered, applied in order.\n")
    return tmp_path.resolve()


def run_hook(project_root, payload, raw=None):
    """Run the hook the way Claude Code does: JSON on stdin, project root in the environment."""
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(project_root)}
    data = raw if raw is not None else json.dumps(payload)
    return subprocess.run(
        [sys.executable, str(HOOK)], input=data, capture_output=True, text=True, env=env
    )


def tool_call(project_root, tool, **tool_input):
    return {
        "hook_event_name": "PreToolUse",
        "cwd": str(project_root),
        "tool_name": tool,
        "tool_input": tool_input,
    }


def bash(project_root, command):
    return tool_call(project_root, "Bash", command=command)


# --- the recorded inputs: what the hook really receives ---------------------------------------


def test_recorded_write_outside_the_protected_folder_is_allowed(project):
    payload = json.loads((FIXTURES / "hook-pretooluse-write.json").read_text())
    payload["cwd"] = str(project)
    payload["tool_input"]["file_path"] = str(project / "notes.txt")
    result = run_hook(project, payload)
    assert result.returncode == 0, result.stderr


def test_recorded_write_into_an_applied_migration_is_blocked(project):
    payload = json.loads((FIXTURES / "hook-pretooluse-write.json").read_text())
    payload["cwd"] = str(project)
    payload["tool_input"]["file_path"] = str(project / "migrations" / "0001_initial.sql")
    result = run_hook(project, payload)
    assert result.returncode == 2
    assert "migrations/000" in result.stderr  # tells the agent what to do instead


def test_recorded_bash_input_that_does_not_touch_migrations_is_allowed(project):
    payload = json.loads((FIXTURES / "hook-pretooluse-bash.json").read_text())
    result = run_hook(project, payload)
    assert result.returncode == 0, result.stderr


# --- Edit and Write ----------------------------------------------------------------------------


def test_edit_of_an_applied_migration_is_blocked(project):
    path = project / "migrations" / "0001_initial.sql"
    result = run_hook(project, tool_call(project, "Edit", file_path=str(path), old_string="t"))
    assert result.returncode == 2
    assert "is an applied migration" in result.stderr
    assert "applied migrations are history" in result.stderr.lower()
    assert "is under" not in result.stderr
    assert "migrations/0002_<name>.sql" in result.stderr


def test_write_over_an_applied_migration_is_blocked(project):
    path = project / "migrations" / "0001_initial.sql"
    result = run_hook(project, tool_call(project, "Write", file_path=str(path), content="x"))
    assert result.returncode == 2


def test_a_new_numbered_migration_is_allowed(project):
    path = project / "migrations" / "0002_bookings_index.sql"
    result = run_hook(project, tool_call(project, "Write", file_path=str(path), content="x"))
    assert result.returncode == 0, result.stderr


def test_a_new_file_that_is_not_a_numbered_migration_is_blocked(project):
    path = project / "migrations" / "notes.txt"
    result = run_hook(project, tool_call(project, "Write", file_path=str(path), content="x"))
    assert result.returncode == 2
    assert "is not a numbered migration name" in result.stderr
    assert "0002_<name>.sql" in result.stderr


def test_the_readme_in_the_folder_is_protected_but_not_called_a_migration(project):
    path = project / "migrations" / "README.md"
    result = run_hook(project, tool_call(project, "Edit", file_path=str(path)))
    assert result.returncode == 2
    assert "applied migration" not in result.stderr
    assert "protected folder migrations/" in result.stderr
    assert "only new numbered migration files may be added" in result.stderr.lower()
    assert "migrations/0002_<name>.sql" in result.stderr


def test_the_folder_itself_is_protected_and_the_message_says_so(project):
    result = run_hook(project, bash(project, "mv migrations old-migrations"))
    assert result.returncode == 2
    assert "applied migration" not in result.stderr
    assert "protected folder migrations/" in result.stderr
    assert "only new numbered migration files may be added" in result.stderr.lower()


def test_copying_a_new_numbered_file_into_the_folder_is_allowed(project):
    """cp new.sql migrations/0002_x.sql adds a correctly named new file, which is the right move."""
    result = run_hook(project, bash(project, "cp /tmp/new.sql migrations/0002_audit_note.sql"))
    assert result.returncode == 0, result.stderr


def test_copying_over_an_existing_migration_is_still_blocked_as_an_applied_migration(project):
    result = run_hook(project, bash(project, "cp /tmp/new.sql migrations/0001_initial.sql"))
    assert result.returncode == 2
    assert "is an applied migration" in result.stderr


def test_a_new_file_that_reuses_a_number_is_blocked(project):
    path = project / "migrations" / "0001_other.sql"
    result = run_hook(project, tool_call(project, "Write", file_path=str(path), content="x"))
    assert result.returncode == 2
    assert "reuses number 0001" in result.stderr
    assert "migrations/0002_<name>.sql" in result.stderr


def test_only_the_name_pattern_and_a_reused_number_are_checked_so_a_gap_passes(project):
    """The check is the name pattern plus 'number not taken'. It does not demand the next number."""
    path = project / "migrations" / "0007_gap.sql"
    result = run_hook(project, tool_call(project, "Write", file_path=str(path), content="x"))
    assert result.returncode == 0, result.stderr


def test_editing_a_file_elsewhere_is_allowed(project):
    path = project / "app" / "db.py"
    result = run_hook(project, tool_call(project, "Edit", file_path=str(path)))
    assert result.returncode == 0


def test_a_folder_that_only_looks_similar_is_allowed(project):
    path = project / "migrations_notes" / "idea.md"
    result = run_hook(project, tool_call(project, "Write", file_path=str(path), content="x"))
    assert result.returncode == 0


def test_a_notebook_edit_is_covered_too(project):
    path = project / "migrations" / "0001_initial.sql"
    result = run_hook(project, tool_call(project, "NotebookEdit", notebook_path=str(path)))
    assert result.returncode == 2


# --- path spelling -----------------------------------------------------------------------------


def test_a_relative_path_is_resolved_against_the_project_root(project):
    result = run_hook(project, tool_call(project, "Edit", file_path="migrations/0001_initial.sql"))
    assert result.returncode == 2


def test_path_traversal_back_into_the_folder_is_blocked(project):
    sneaky = str(project / "migrations" / ".." / "migrations" / "0001_initial.sql")
    result = run_hook(project, tool_call(project, "Edit", file_path=sneaky))
    assert result.returncode == 2


def test_a_dot_segment_does_not_hide_the_folder(project):
    result = run_hook(
        project, tool_call(project, "Edit", file_path="./app/../migrations/0001_initial.sql")
    )
    assert result.returncode == 2


def test_a_symlink_into_the_folder_is_followed(project):
    (project / "shortcut").symlink_to(project / "migrations")
    target = project / "shortcut" / "0001_initial.sql"
    result = run_hook(project, tool_call(project, "Edit", file_path=str(target)))
    assert result.returncode == 2


# --- Bash: what a command check can and cannot catch -------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "sed -i 's/t/u/' migrations/0001_initial.sql",
        "sed -i.bak 's/t/u/' ./migrations/0001_initial.sql",
        "echo 'ALTER TABLE t ADD c TEXT;' >> migrations/0001_initial.sql",
        "echo x > migrations/0001_initial.sql",
        "echo x >migrations/0001_initial.sql",
        "cat new.sql | tee migrations/0001_initial.sql",
        "rm migrations/0001_initial.sql",
        "mv migrations/0001_initial.sql /tmp/old.sql",
        "cp /tmp/new.sql migrations/0001_initial.sql",
        "uv run pytest -q && sed -i 's/t/u/' migrations/0001_initial.sql",
        f"sed -i 's/t/u/' {'{root}'}/migrations/0001_initial.sql",
        "cd migrations && sed -i 's/t/u/' 0001_initial.sql",
        "perl -pi -e 's/t/u/' migrations/0001_initial.sql",
    ],
)
def test_bash_commands_that_write_into_an_applied_migration_are_blocked(project, command):
    result = run_hook(project, bash(project, command.replace("{root}", str(project))))
    assert result.returncode == 2, command
    assert "0002_<name>.sql" in result.stderr


@pytest.mark.parametrize(
    "command",
    [
        "ls migrations",
        "cat migrations/0001_initial.sql",
        "grep -n CREATE migrations/0001_initial.sql",
        "echo 'the migrations folder is history'",
        "cp migrations/0001_initial.sql /tmp/copy.sql",
        "git log --oneline -- migrations/",
        "uv run pytest -q",
        "sed -n '1,5p' migrations/0001_initial.sql",
        "cat > migrations/0002_bookings_index.sql",
    ],
)
def test_harmless_bash_commands_that_mention_the_folder_are_allowed(project, command):
    result = run_hook(project, bash(project, command))
    assert result.returncode == 0, (command, result.stderr)


def test_bash_cannot_see_through_a_script_or_a_variable(project):
    """The honest limit: a text check on a command line is not a sandbox.

    This test pins the gap so nobody mistakes the hook for a guarantee. Each command below does
    write into the folder, and the hook lets it through. Closing the gap is the job of the
    sandbox in a later module and of the review rule on the pull request.
    """
    gaps = [
        'D=migr"ations"; sed -i "s/t/u/" $D/0001_initial.sql',
        "python -c \"open('migrations/0001_initial.sql','w').write('x')\"",
        "bash -c 'sed -i s/t/u/ migrations/0001_initial.sql'",
        # the families found by hand after the first runs
        "python3 - <<'E'\nopen('migrations/0001_initial.sql', 'w').write('x')\nE",
        'rm "$(printf \'migrations/%s\' 0001_initial.sql)"',
        "ls migrations/*.sql | xargs rm",
        "find migrations -name '0001*' -delete",
        "rsync /tmp/new.sql migrations/0001_initial.sql",
        "git checkout HEAD~1 -- migrations/0001_initial.sql",
        "git restore --source=HEAD~1 migrations/0001_initial.sql",
        "bash -c 'D=migrations; rm $D/0001_initial.sql'",
    ]
    for command in gaps:
        assert run_hook(project, bash(project, command)).returncode == 0, command


# --- input the hook cannot trust ---------------------------------------------------------------


def test_malformed_json_fails_closed(project):
    result = run_hook(project, None, raw="{not json")
    assert result.returncode == 2
    assert "could not read" in result.stderr.lower()


def test_an_empty_input_fails_closed(project):
    assert run_hook(project, None, raw="").returncode == 2


def test_a_write_tool_without_a_path_fails_closed(project):
    assert run_hook(project, tool_call(project, "Edit")).returncode == 2


def test_a_tool_the_hook_does_not_guard_is_allowed(project):
    read = tool_call(project, "Read", file_path="migrations/0001_initial.sql")
    assert run_hook(project, read).returncode == 0
    assert run_hook(project, tool_call(project, "Grep", pattern="CREATE")).returncode == 0
