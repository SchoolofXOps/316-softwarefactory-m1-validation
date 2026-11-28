"""Tests for factory/hooks/fast-checks.py, the Stop hook.

The real checks (ruff, the architecture lint, pytest) are replaced by stub commands through
FAST_CHECKS_JSON, so these tests run in milliseconds and need no application. The Stop input is
a recorded one (tests/fixtures/hook-stop.json) with only the fields we vary changed.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[1] / "hooks" / "fast-checks.py"
FIXTURES = Path(__file__).parent / "fixtures"

PASS = [sys.executable, "-c", "print('fine')"]
FAIL = [sys.executable, "-c", "print('E501 line too long'); raise SystemExit(1)"]
HANG = [sys.executable, "-c", "import time; time.sleep(30)"]


@pytest.fixture
def repo(tmp_path):
    """A git repository with an uncommitted change, so the hook has something to check."""
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    (root / "a.py").write_text("x = 1\n")
    return root


def stop_input(session="s1", active=False):
    payload = json.loads((FIXTURES / "hook-stop.json").read_text())
    payload["session_id"] = session
    payload["stop_hook_active"] = active
    return payload


def run_hook(repo, checks, payload=None, tmp_path=None, **env):
    environment = {
        **os.environ,
        "CLAUDE_PROJECT_DIR": str(repo),
        "FAST_CHECKS_JSON": json.dumps([{"name": n, "cmd": c} for n, c in checks]),
        "FAST_CHECKS_STATE_DIR": str(repo.parent / "state"),
        **{k: str(v) for k, v in env.items()},
    }
    (repo.parent / "state").mkdir(exist_ok=True)
    return subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps(payload or stop_input()),
        capture_output=True,
        text=True,
        env=environment,
        cwd=repo,
    )


def decision(result):
    return json.loads(result.stdout) if result.stdout.strip() else None


def test_all_checks_passing_lets_the_agent_stop(repo):
    result = run_hook(repo, [("ruff", PASS), ("tests", PASS)])
    assert result.returncode == 0
    assert decision(result) is None


def test_a_failing_check_blocks_the_stop_and_shows_its_output(repo):
    result = run_hook(repo, [("ruff", FAIL), ("tests", PASS)])
    assert result.returncode == 0  # the block is the JSON decision, not the exit code
    out = decision(result)
    assert out["decision"] == "block"
    assert "ruff" in out["reason"]
    assert "E501 line too long" in out["reason"]


def test_every_failure_is_reported_not_just_the_first(repo):
    result = run_hook(repo, [("ruff", FAIL), ("arch", FAIL), ("tests", PASS)])
    reason = decision(result)["reason"]
    assert "ruff" in reason and "arch" in reason


def test_a_clean_working_tree_skips_the_checks(tmp_path):
    root = tmp_path / "clean"
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    result = run_hook(root, [("ruff", FAIL)])
    assert result.returncode == 0
    assert decision(result) is None  # nothing changed, so nothing to check


def test_a_hung_check_counts_as_a_failure(repo):
    result = run_hook(repo, [("tests", HANG)], FAST_CHECKS_TIMEOUT=1)
    assert "timed out" in decision(result)["reason"]


def test_a_check_that_is_not_installed_counts_as_a_failure(repo):
    result = run_hook(repo, [("ruff", ["no-such-command-here"])])
    assert "not found" in decision(result)["reason"]


def test_long_output_is_cut_to_the_tail(repo):
    noisy = [sys.executable, "-c", "[print('line', i) for i in range(500)]; raise SystemExit(1)"]
    reason = decision(run_hook(repo, [("tests", noisy)]))["reason"]
    assert "line 499" in reason
    assert "line 0\n" not in reason
    assert len(reason.splitlines()) < 100


# --- the loop guard ------------------------------------------------------------------------------


def test_the_hook_blocks_at_most_the_cap_then_lets_the_agent_stop(repo):
    outcomes = []
    for _ in range(6):
        payload = stop_input("s2", active=True)
        result = run_hook(repo, [("tests", FAIL)], payload, FAST_CHECKS_MAX_BLOCKS=3)
        outcomes.append("block" if decision(result) else "stop")
    assert outcomes == ["block", "block", "block", "stop", "stop", "stop"]


def test_the_cap_is_counted_per_session(repo):
    for _ in range(3):
        run_hook(repo, [("tests", FAIL)], stop_input("one", active=True), FAST_CHECKS_MAX_BLOCKS=3)
    other = run_hook(repo, [("tests", FAIL)], stop_input("two"), FAST_CHECKS_MAX_BLOCKS=3)
    assert decision(other)["decision"] == "block"


def test_stopping_after_the_cap_leaves_a_note_on_stderr(repo):
    for _ in range(3):
        run_hook(repo, [("tests", FAIL)], stop_input("s3"), FAST_CHECKS_MAX_BLOCKS=3)
    last = run_hook(repo, [("tests", FAIL)], stop_input("s3"), FAST_CHECKS_MAX_BLOCKS=3)
    assert decision(last) is None
    assert "giving up" in last.stderr.lower()


def test_without_a_session_id_the_documented_field_is_the_guard(repo):
    payload = stop_input()
    del payload["session_id"]
    first = run_hook(repo, [("tests", FAIL)], payload)
    assert decision(first)["decision"] == "block"
    payload["stop_hook_active"] = True
    second = run_hook(repo, [("tests", FAIL)], payload)
    assert decision(second) is None  # already continued once; do not block again


def test_a_passing_run_resets_the_count(repo):
    for _ in range(2):
        run_hook(repo, [("tests", FAIL)], stop_input("s4"), FAST_CHECKS_MAX_BLOCKS=3)
    run_hook(repo, [("tests", PASS)], stop_input("s4"), FAST_CHECKS_MAX_BLOCKS=3)
    again = run_hook(repo, [("tests", FAIL)], stop_input("s4"), FAST_CHECKS_MAX_BLOCKS=3)
    assert decision(again)["decision"] == "block"


def test_unreadable_input_does_not_trap_the_agent(repo):
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(repo)}
    result = subprocess.run(
        [sys.executable, str(HOOK)],
        input="{nope",
        capture_output=True,
        text=True,
        env=env,
        cwd=repo,
    )
    assert result.returncode == 0  # a Stop hook that cannot read its input must not block forever
