"""Tests for factory/issue_status.py: one marker comment per issue, and label changes.

`gh` is replaced by a stub on PATH that records every call and answers from a JSON file, so the
tests run with no network and no token.
"""

import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "issue_status.py"

STUB = """#!/bin/sh
# records the call, then answers like gh would
echo "$@" >> "$STUB_CALLS"
case "$*" in
  *"--paginate"*) cat "$STUB_COMMENTS" ;;
  *"issue edit"*) exit "${STUB_EDIT_EXIT:-0}" ;;
  *) echo "{}" ;;
esac
"""


@pytest.fixture
def stub(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(STUB)
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    calls = tmp_path / "calls.txt"
    comments = tmp_path / "comments.json"
    comments.write_text("")
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "STUB_CALLS": str(calls),
        "STUB_COMMENTS": str(comments),
        "GITHUB_REPOSITORY": "<you>/courseflow-factory",
    }
    return env, calls, comments, tmp_path


def run(env, *args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, **env},
    )


def calls_of(path):
    return path.read_text().splitlines() if path.exists() else []


def test_comment_creates_one_when_no_marker_comment_exists(stub):
    env, calls, comments, tmp = stub
    comments.write_text("")  # gh --jq prints nothing when nothing matches
    body = tmp / "body.md"
    body.write_text("Escalated after 2 repair rounds.")
    result = run(env, "comment", "--issue", "12", "--body-file", str(body))
    assert result.returncode == 0, result.stderr
    lines = calls_of(calls)
    assert any(line.startswith("issue comment 12") for line in lines)
    assert not any("-X PATCH" in line for line in lines)


def test_comment_updates_the_existing_marker_comment_instead_of_adding_another(stub):
    env, calls, comments, tmp = stub
    comments.write_text("987654\n")  # the id gh --jq returns for the marker comment
    body = tmp / "body.md"
    body.write_text("Cancelled.")
    result = run(env, "comment", "--issue", "12", "--body-file", str(body))
    assert result.returncode == 0, result.stderr
    lines = calls_of(calls)
    assert any("-X PATCH" in line and "comments/987654" in line for line in lines)
    assert not any(line.startswith("issue comment") for line in lines)


def test_the_marker_is_written_into_the_body_that_is_sent(stub):
    env, calls, comments, tmp = stub
    body = tmp / "body.md"
    body.write_text("Hello")
    run(env, "comment", "--issue", "12", "--body-file", str(body), "--dry-run")
    # --dry-run prints the final body and calls nothing
    result = run(env, "comment", "--issue", "12", "--body-file", str(body), "--dry-run")
    assert result.stdout.startswith("<!-- factory-implementer -->\n")
    assert "Hello" in result.stdout
    assert calls_of(calls) == []


def test_the_marker_is_not_doubled_if_the_body_already_has_it(stub):
    env, _, _, tmp = stub
    body = tmp / "body.md"
    body.write_text("<!-- factory-implementer -->\nAlready marked")
    result = run(env, "comment", "--issue", "12", "--body-file", str(body), "--dry-run")
    assert result.stdout.count("<!-- factory-implementer -->") == 1


def test_an_empty_body_is_refused(stub):
    env, calls, _, tmp = stub
    body = tmp / "body.md"
    body.write_text("   \n")
    result = run(env, "comment", "--issue", "12", "--body-file", str(body))
    assert result.returncode == 2
    assert calls_of(calls) == []


def test_a_very_long_body_is_cut_below_the_comment_limit(stub):
    env, _, _, tmp = stub
    body = tmp / "body.md"
    body.write_text("x" * 100000)
    result = run(env, "comment", "--issue", "12", "--body-file", str(body), "--dry-run")
    assert len(result.stdout) < 65536


def test_labels_add_and_remove_in_one_call(stub):
    env, calls, _, _ = stub
    result = run(
        env, "labels", "--issue", "12", "--add", "needs-human", "--remove", "factory:build"
    )
    assert result.returncode == 0
    line = calls_of(calls)[0]
    assert "issue edit 12" in line
    assert "--add-label needs-human" in line
    assert "--remove-label factory:build" in line


def test_removing_a_label_that_is_not_there_is_not_an_error(stub):
    env, _, _, _ = stub
    env = {**env, "STUB_EDIT_EXIT": "0"}
    assert run(env, "labels", "--issue", "12", "--remove", "factory:build").returncode == 0


def test_a_failing_label_change_is_reported(stub):
    env, _, _, _ = stub
    env = {**env, "STUB_EDIT_EXIT": "1"}
    assert run(env, "labels", "--issue", "12", "--add", "needs-human").returncode == 1


def test_labels_with_nothing_to_do_is_a_usage_error(stub):
    env, _, _, _ = stub
    assert run(env, "labels", "--issue", "12").returncode == 2


def test_issue_must_be_a_number(stub):
    env, calls, _, _ = stub
    result = run(env, "labels", "--issue", "12; rm -rf /", "--add", "x")
    assert result.returncode == 2
    assert calls_of(calls) == []


def test_label_names_cannot_smuggle_an_option(stub):
    env, calls, _, _ = stub
    result = run(env, "labels", "--issue", "12", "--add", "--repo=evil/evil")
    assert result.returncode == 2
    assert calls_of(calls) == []
