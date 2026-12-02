"""Tests for factory/run_state.py: what happened in this run, read from the files it left.

Three jobs: check an agent attempt (check-agent), shrink an execution file to what is safe to keep
(slim), and name the outcome of the whole build (decide).
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
SCRIPT = HERE.parent / "run_state.py"
sys.path.insert(0, str(SCRIPT.parent))

import run_state  # noqa: E402


def write(folder, name, data):
    (folder / name).write_text(json.dumps(data))


def gates(passed):
    return {
        "round": 0,
        "passed": passed,
        "gates": [
            {"name": "tests", "command": "uv run pytest -q", "exit_code": 0 if passed else 1}
        ],
    }


# --- decide ----------------------------------------------------------------------------------


def test_gates_passed_in_round_zero_means_pr_ready(tmp_path):
    write(tmp_path, "check-0.json", {"is_error": False})
    write(tmp_path, "paths-0.json", {"ok": True, "violations": []})
    write(tmp_path, "gates-0.json", gates(True))
    result = run_state.decide(tmp_path)
    assert result["outcome"] == "pr_ready"
    assert result["rounds_used"] == 0


def test_a_repair_that_passes_is_pr_ready_with_rounds_counted(tmp_path):
    for n in (0, 1):
        write(tmp_path, f"check-{n}.json", {"is_error": False})
        write(tmp_path, f"paths-{n}.json", {"ok": True, "violations": []})
    write(tmp_path, "gates-0.json", gates(False))
    write(tmp_path, "gates-1.json", gates(True))
    result = run_state.decide(tmp_path)
    assert result["outcome"] == "pr_ready"
    assert result["rounds_used"] == 1


def test_gates_still_failing_after_the_last_round_is_gates_failed(tmp_path):
    for n in (0, 1, 2):
        write(tmp_path, f"check-{n}.json", {"is_error": False})
        write(tmp_path, f"paths-{n}.json", {"ok": True, "violations": []})
        write(tmp_path, f"gates-{n}.json", gates(False))
        (tmp_path / f"gates-{n}.txt").write_text(
            "=== PASS ruff ===\n$ uv run ruff check\nok\n\n"
            "=== FAIL acceptance known-bug 1/4 (exit 1) ===\n$ uv run pytest\nAssertionError\n"
        )
    result = run_state.decide(tmp_path)
    assert result["outcome"] == "gates_failed"
    assert result["rounds_used"] == 2
    assert "acceptance known-bug 1/4" in result["text"]
    assert "AssertionError" in result["text"]
    assert "=== PASS ruff" not in result["text"]  # only what failed


def test_an_agent_error_wins_and_carries_the_agents_text(tmp_path):
    write(tmp_path, "check-0.json", {"is_error": True, "result": "Failed to authenticate. 401"})
    result = run_state.decide(tmp_path)
    assert result["outcome"] == "agent_error"
    assert "Failed to authenticate" in result["text"]


def test_an_agent_error_in_a_repair_round_is_still_an_agent_error(tmp_path):
    write(tmp_path, "check-0.json", {"is_error": False})
    write(tmp_path, "paths-0.json", {"ok": True, "violations": []})
    write(tmp_path, "gates-0.json", gates(False))
    write(tmp_path, "check-1.json", {"is_error": True, "result": "rate limited"})
    result = run_state.decide(tmp_path)
    assert result["outcome"] == "agent_error"
    assert result["rounds_used"] == 1


def test_a_path_violation_is_named_with_the_paths(tmp_path):
    write(tmp_path, "check-0.json", {"is_error": False})
    write(
        tmp_path,
        "paths-0.json",
        {"ok": False, "violations": [{"path": "factory/x.py", "status": "M", "reason": "no"}]},
    )
    result = run_state.decide(tmp_path)
    assert result["outcome"] == "path_violation"
    assert "factory/x.py" in result["text"]


def test_nothing_changed_is_its_own_outcome(tmp_path):
    write(tmp_path, "check-0.json", {"is_error": False})
    write(tmp_path, "paths-0.json", {"ok": True, "changed": [], "violations": []})
    write(tmp_path, "gates-0.json", gates(True))
    assert run_state.decide(tmp_path)["outcome"] == "no_change"


def test_no_files_is_incomplete_not_a_guess(tmp_path):
    assert run_state.decide(tmp_path)["outcome"] == "incomplete"


def test_long_failure_text_is_cut(tmp_path):
    write(tmp_path, "check-0.json", {"is_error": False})
    write(tmp_path, "paths-0.json", {"ok": True, "violations": []})
    write(tmp_path, "gates-0.json", gates(False))
    (tmp_path / "gates-0.txt").write_text("=== FAIL tests (exit 1) ===\n" + "x\n" * 10000)
    text = run_state.decide(tmp_path)["text"]
    assert len(text) <= run_state.TEXT_LIMIT + 200
    assert "cut" in text


# --- check-agent -----------------------------------------------------------------------------


def run_cli(*args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], capture_output=True, text=True, check=False
    )


def test_check_agent_passes_a_clean_result_and_records_it(tmp_path):
    shutil.copy(FIXTURES / "exec-no-hooks.json", tmp_path / "exec-in.json")
    result = run_cli(
        "check-agent", "--exec-file", str(tmp_path / "exec-in.json"), "--round", "0",
        "--out-dir", str(tmp_path),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads((tmp_path / "check-0.json").read_text())["is_error"] is False
    assert (tmp_path / "exec-0.json").exists()
    # The saved copy is the slim one: no tool outputs, no tool inputs.
    saved = json.loads((tmp_path / "exec-0.json").read_text())
    assert all(m.get("type") in {"system", "result"} for m in saved)


def test_check_agent_fails_when_the_agent_reported_an_error_and_prints_the_text(tmp_path):
    src = tmp_path / "in.json"
    src.write_text(
        json.dumps([{"type": "result", "subtype": "success", "is_error": True,
                     "result": "Failed to authenticate. API Error: 401"}])
    )
    result = run_cli("check-agent", "--exec-file", str(src), "--round", "0",
                     "--out-dir", str(tmp_path))
    assert result.returncode == 1
    assert "Failed to authenticate" in result.stdout
    assert json.loads((tmp_path / "check-0.json").read_text())["is_error"] is True


def test_check_agent_fails_when_there_is_no_execution_file(tmp_path):
    result = run_cli("check-agent", "--exec-file", str(tmp_path / "none.json"),
                     "--round", "1", "--out-dir", str(tmp_path))
    assert result.returncode == 1
    assert json.loads((tmp_path / "check-1.json").read_text())["is_error"] is True


def test_check_agent_fails_when_a_stop_reason_says_the_turn_limit_was_hit(tmp_path):
    src = tmp_path / "in.json"
    src.write_text(json.dumps([{"type": "result", "subtype": "error_max_turns",
                                "is_error": True, "num_turns": 1}]))
    result = run_cli("check-agent", "--exec-file", str(src), "--round", "0",
                     "--out-dir", str(tmp_path))
    assert result.returncode == 1
    assert "error_max_turns" in result.stdout


# --- slim ------------------------------------------------------------------------------------


def test_slim_keeps_init_hooks_and_result_and_drops_the_conversation():
    messages = json.loads((FIXTURES / "exec-pretool-block.json").read_text())
    slim = run_state.slim(messages)
    kinds = {(m.get("type"), m.get("subtype")) for m in slim}
    assert ("assistant", None) not in kinds and ("user", None) not in kinds
    assert ("system", "init") in kinds
    assert ("system", "hook_response") in kinds
    result = next(m for m in slim if m["type"] == "result")
    # the denied commands are gone, the count stays
    assert all(set(d) == {"tool_name"} for d in result["permission_denials"])
    assert len(result["permission_denials"]) == len(
        next(m for m in messages if m["type"] == "result")["permission_denials"]
    )


# --- workflow commands in text we print -------------------------------------------------------


def test_text_that_would_be_read_as_a_workflow_command_is_defused():
    text = "fine\n::add-mask::hunter2\n  ::error::x\nstill fine"
    safe = run_state.defuse(text)
    assert not any(line.lstrip().startswith("::") for line in safe.splitlines())
    assert "add-mask" in safe  # still readable


def test_check_agent_prints_the_agents_words_defused(tmp_path):
    src = tmp_path / "in.json"
    src.write_text(json.dumps([{"type": "result", "subtype": "success", "is_error": True,
                                "result": "oops\n::stop-commands::abc"}]))
    result = run_cli("check-agent", "--exec-file", str(src), "--round", "0",
                     "--out-dir", str(tmp_path))
    assert "\n::stop-commands" not in result.stdout


def test_a_turn_limit_error_has_no_result_text_so_the_words_come_from_the_subtype(tmp_path):
    # Measured in a real run: with --max-turns 1 the result message has is_error true,
    # subtype "error_max_turns", terminal_reason "max_turns" and an EMPTY result field.
    src = tmp_path / "in.json"
    src.write_text(json.dumps([{"type": "result", "subtype": "error_max_turns", "is_error": True,
                                "terminal_reason": "max_turns", "num_turns": 2, "result": ""}]))
    run_cli("check-agent", "--exec-file", str(src), "--round", "0", "--out-dir", str(tmp_path))
    decided = run_state.decide(tmp_path)
    assert decided["outcome"] == "agent_error"
    assert "error_max_turns" in decided["text"]
    assert "turn limit" in decided["text"]
    assert "left no result" not in decided["text"]
