"""Tests for factory/run_gates.py: the workflow's own checks, run after each agent attempt."""

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "run_gates.py"
sys.path.insert(0, str(SCRIPT.parent))

import run_gates  # noqa: E402


def fake(name, code, text=""):
    script = f"import sys; print({text!r}); sys.exit({code})"
    return {"name": name, "cmd": [sys.executable, "-c", script]}


def run(tmp_path, gates, *extra):
    env_gates = json.dumps(gates)
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--round", "1", "--out-dir", str(tmp_path), *extra],
        capture_output=True,
        text=True,
        check=False,
        env={"FACTORY_GATES_JSON": env_gates, "PATH": "/usr/bin:/bin"},
    )


def test_all_gates_pass(tmp_path):
    result = run(tmp_path, [fake("one", 0, "fine"), fake("two", 0)])
    assert result.returncode == 0
    record = json.loads((tmp_path / "gates-1.json").read_text())
    assert record["passed"] is True
    assert [g["exit_code"] for g in record["gates"]] == [0, 0]
    assert record["round"] == 1


def test_a_failing_gate_fails_the_round_but_every_gate_still_runs(tmp_path):
    result = run(tmp_path, [fake("ruff", 1, "E501 line too long"), fake("tests", 1, "2 failed")])
    assert result.returncode == 1
    record = json.loads((tmp_path / "gates-1.json").read_text())
    assert record["passed"] is False
    assert [g["name"] for g in record["gates"]] == ["ruff", "tests"]
    text = (tmp_path / "gates-1.txt").read_text()
    # The repair round reads this file, so it must carry every failure, not just the first.
    assert "E501 line too long" in text and "2 failed" in text


def test_the_text_file_marks_passes_and_failures_and_shows_the_command(tmp_path):
    run(tmp_path, [fake("ok", 0, "all good"), fake("bad", 3, "boom")])
    text = (tmp_path / "gates-1.txt").read_text()
    assert "PASS ok" in text
    assert "FAIL bad (exit 3)" in text
    assert "$ " in text


def test_long_output_keeps_the_tail(tmp_path):
    long = "\\n".join(f"line {i}" for i in range(500))
    script = f"print('{long}'); import sys; sys.exit(1)"
    gates = [{"name": "noisy", "cmd": [sys.executable, "-c", script]}]
    run(tmp_path, gates)
    text = (tmp_path / "gates-1.txt").read_text()
    assert "line 499" in text
    assert "line 0\n" not in text
    assert "omitted" in text


def test_a_missing_command_is_a_failed_gate_not_a_crash(tmp_path):
    gates = [{"name": "ghost", "cmd": ["definitely-not-a-command-xyz"]}]
    result = run(tmp_path, gates)
    assert result.returncode == 1
    record = json.loads((tmp_path / "gates-1.json").read_text())
    assert record["gates"][0]["exit_code"] == 127


def test_a_gate_that_hangs_is_stopped_at_the_timeout(tmp_path):
    gates = [{"name": "hang", "cmd": [sys.executable, "-c", "import time; time.sleep(30)"]}]
    result = run(tmp_path, gates, "--timeout", "1")
    assert result.returncode == 1
    record = json.loads((tmp_path / "gates-1.json").read_text())
    assert record["gates"][0]["exit_code"] == 124


def test_default_gates_are_ruff_lint_and_tests_in_that_order():
    gates = run_gates.default_gates(acceptance=None)
    # Module 12 adds a fourth standing gate after these three (test_typecheck_ratchet.py).
    assert [g["name"] for g in gates][:3] == ["ruff", "architecture lint", "tests"]
    assert gates[0]["cmd"] == ["uv", "run", "ruff", "check"]
    assert gates[2]["cmd"] == ["uv", "run", "pytest", "-q"]


def test_a_named_acceptance_check_adds_its_commands_after_the_defaults():
    gates = run_gates.default_gates(acceptance="known-bug")
    names = [g["name"] for g in gates]
    # Module 12: the standing gates are four now; the acceptance commands follow them.
    assert names[:4] == ["ruff", "architecture lint", "tests", "strict types"]
    assert names[4:] == ["acceptance known-bug 1/4", "acceptance known-bug 2/4",
                         "acceptance known-bug 3/4", "acceptance known-bug 4/4"]
    assert gates[4]["cmd"] == ["uv", "run", "pytest", "tests/known_bugs", "-q"]


def test_an_unknown_acceptance_name_is_refused(tmp_path):
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--round", "0", "--out-dir", str(tmp_path),
         "--acceptance", "rm-rf"],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 2


def test_output_that_looks_like_a_workflow_command_is_defused(tmp_path):
    gates = [fake("loud", 1, "::error::forged\n::add-mask::x")]
    result = run(tmp_path, gates)
    for text in (result.stdout, (tmp_path / "gates-1.txt").read_text()):
        assert not any(line.lstrip().startswith("::") for line in text.splitlines())
