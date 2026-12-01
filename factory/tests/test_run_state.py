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


TREE = "a" * 40


def paths(ok=True, **extra):
    return {"ok": ok, "changed": ["app/a.py"], "violations": [], "tree": TREE, **extra}


def gates(passed, round_no=0, tree=TREE):
    return {
        "round": round_no,
        "passed": passed,
        "tree": tree,
        "gates": [
            {"name": "tests", "command": "uv run pytest -q", "exit_code": 0 if passed else 1}
        ],
    }


# --- decide ----------------------------------------------------------------------------------


def test_gates_passed_in_round_zero_means_pr_ready(tmp_path):
    write(tmp_path, "check-0.json", {"is_error": False})
    write(tmp_path, "paths-0.json", paths())
    write(tmp_path, "gates-0.json", gates(True))
    result = run_state.decide(tmp_path, 0)
    assert result["outcome"] == "pr_ready"
    assert result["rounds_used"] == 0


def test_a_repair_that_passes_is_pr_ready_with_rounds_counted(tmp_path):
    for n in (0, 1):
        write(tmp_path, f"check-{n}.json", {"is_error": False})
        write(tmp_path, f"paths-{n}.json", paths())
    write(tmp_path, "gates-0.json", gates(False))
    write(tmp_path, "gates-1.json", gates(True, 1))
    result = run_state.decide(tmp_path, 1)
    assert result["outcome"] == "pr_ready"
    assert result["rounds_used"] == 1


def test_gates_still_failing_after_the_last_round_is_gates_failed(tmp_path):
    for n in (0, 1, 2):
        write(tmp_path, f"check-{n}.json", {"is_error": False})
        write(tmp_path, f"paths-{n}.json", paths())
        write(tmp_path, f"gates-{n}.json", gates(False, n))
        (tmp_path / f"gates-{n}.txt").write_text(
            "=== PASS ruff ===\n$ uv run ruff check\nok\n\n"
            "=== FAIL acceptance known-bug 1/4 (exit 1) ===\n$ uv run pytest\nAssertionError\n"
        )
    result = run_state.decide(tmp_path, 2)
    assert result["outcome"] == "gates_failed"
    assert result["rounds_used"] == 2
    assert "acceptance known-bug 1/4" in result["text"]
    assert "AssertionError" in result["text"]
    assert "=== PASS ruff" not in result["text"]  # only what failed


def test_an_agent_error_wins_and_carries_the_agents_text(tmp_path):
    write(tmp_path, "check-0.json", {"is_error": True, "result": "Failed to authenticate. 401"})
    result = run_state.decide(tmp_path, 0)
    assert result["outcome"] == "agent_error"
    assert "Failed to authenticate" in result["text"]


def test_an_agent_error_in_a_repair_round_is_still_an_agent_error(tmp_path):
    write(tmp_path, "check-0.json", {"is_error": False})
    write(tmp_path, "paths-0.json", paths())
    write(tmp_path, "gates-0.json", gates(False))
    write(tmp_path, "check-1.json", {"is_error": True, "result": "rate limited"})
    result = run_state.decide(tmp_path, 1)
    assert result["outcome"] == "agent_error"
    assert result["rounds_used"] == 1


def test_a_path_violation_is_named_with_the_paths(tmp_path):
    write(tmp_path, "check-0.json", {"is_error": False})
    write(
        tmp_path,
        "paths-0.json",
        {"ok": False, "violations": [{"path": "factory/x.py", "status": "M", "reason": "no"}]},
    )
    result = run_state.decide(tmp_path, 0)
    assert result["outcome"] == "path_violation"
    assert "factory/x.py" in result["text"]


def test_nothing_changed_is_its_own_outcome(tmp_path):
    write(tmp_path, "check-0.json", {"is_error": False})
    write(tmp_path, "paths-0.json", paths(changed=[]))
    write(tmp_path, "gates-0.json", gates(True))
    assert run_state.decide(tmp_path, 0)["outcome"] == "no_change"


def test_no_files_is_incomplete_not_a_guess(tmp_path):
    assert run_state.decide(tmp_path, 0)["outcome"] == "incomplete"


def test_long_failure_text_is_cut(tmp_path):
    write(tmp_path, "check-0.json", {"is_error": False})
    write(tmp_path, "paths-0.json", paths())
    write(tmp_path, "gates-0.json", gates(False))
    (tmp_path / "gates-0.txt").write_text("=== FAIL tests (exit 1) ===\n" + "x\n" * 10000)
    text = run_state.decide(tmp_path, 0)["text"]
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


def test_check_agent_keeps_the_agents_words_in_the_private_file_and_out_of_the_log(tmp_path):
    src = tmp_path / "in.json"
    src.write_text(
        json.dumps([{"type": "result", "subtype": "success", "is_error": True,
                     "result": "Failed to authenticate. API Error: 401"}])
    )
    result = run_cli("check-agent", "--exec-file", str(src), "--round", "0",
                     "--out-dir", str(tmp_path))
    assert result.returncode == 1
    # A log is public in a public repository, and it is not scanned. The words stay in the file.
    assert "Failed to authenticate" not in result.stdout + result.stderr
    record = json.loads((tmp_path / "check-0.json").read_text())
    assert record["is_error"] is True and "Failed to authenticate" in record["result"]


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
    decided = run_state.decide(tmp_path, 0)
    assert decided["outcome"] == "agent_error"
    assert "error_max_turns" in decided["text"]
    assert "turn limit" in decided["text"]
    assert "left no result" not in decided["text"]


# --- Module 9: one expected round, its three files, one tree ------------------------------------


def good_round(folder, n=0, passed=True):
    write(folder, f"check-{n}.json", {"is_error": False})
    write(folder, f"paths-{n}.json", paths())
    write(folder, f"gates-{n}.json", gates(passed, n))


def test_files_of_an_unexpected_later_round_change_nothing(tmp_path):
    good_round(tmp_path, 0, passed=False)
    good_round(tmp_path, 9)
    result = run_state.decide(tmp_path, 0)
    assert result["outcome"] == "gates_failed" and result["rounds_used"] == 0


def test_every_file_of_the_expected_round_is_required(tmp_path):
    for name in ("check-0.json", "paths-0.json", "gates-0.json"):
        good_round(tmp_path)
        assert run_state.decide(tmp_path, 0)["outcome"] == "pr_ready"
        (tmp_path / name).unlink()
        assert run_state.decide(tmp_path, 0)["outcome"] in ("incomplete", "agent_error"), name


def test_the_gates_must_have_run_on_the_tree_the_path_check_judged(tmp_path):
    for record in (gates(True, 0, "b" * 40), gates(True, 1), gates(True, 0, None)):
        good_round(tmp_path)
        write(tmp_path, "gates-0.json", record)
        assert run_state.decide(tmp_path, 0)["outcome"] == "incomplete"
    good_round(tmp_path)
    write(tmp_path, "paths-0.json", {"changed": ["app/a.py"], "tree": TREE})  # no "ok"
    assert run_state.decide(tmp_path, 0)["outcome"] == "incomplete"
    write(tmp_path, "paths-0.json", paths(ok="yes"))
    assert run_state.decide(tmp_path, 0)["outcome"] == "incomplete"


def test_the_command_line_needs_the_round_and_puts_no_free_text_in_the_outputs(tmp_path):
    good_round(tmp_path, 0, passed=False)
    (tmp_path / "gates-0.txt").write_text("=== FAIL tests (exit 1) ===\nMADE-UP-WORDS\n")
    assert run_cli("decide", "--out-dir", str(tmp_path)).returncode == 2
    out = tmp_path / "github-output"
    done = run_cli(
        "decide", "--out-dir", str(tmp_path), "--round", "0", "--github-output", str(out)
    )
    assert done.returncode == 0
    assert out.read_text() == f"outcome=gates_failed\nrounds_used=0\ntree={TREE}\n"
    assert "MADE-UP-WORDS" not in done.stdout + done.stderr
    assert "MADE-UP-WORDS" in (tmp_path / "outcome.txt").read_text()  # private until it is scanned


def test_slim_keeps_only_typed_fields_so_no_free_text_can_travel_in_them():
    words = "MADE-UP-WORDS"
    messages = [
        {"type": "system", "subtype": "init", "tools": [words], "cwd": words},
        {"type": "system", "subtype": "hook_response", "hook_event": words, "output": words,
         "exit_code": words},
        {"type": "system", "subtype": "hook_response", "hook_event": "Stop", "exit_code": 0,
         "output": json.dumps({"decision": "block", "reason": words})},
        {"type": "result", "subtype": words, "terminal_reason": words, "result": words,
         "session_id": words, "num_turns": words, "duration_ms": 5, "total_cost_usd": 0.5,
         "is_error": False, "permission_denials": [{"tool_name": words}, {"tool_name": "Bash"}],
         "extra": words},
    ]  # fmt: skip
    kept = run_state.slim(messages)
    assert words not in json.dumps(kept)
    result = kept[-1]
    assert result["duration_ms"] == 5 and result["num_turns"] is None
    assert [d["tool_name"] for d in result["permission_denials"]] == ["other", "Bash"]
    import evidence

    assert evidence.summarise_round(kept)["stop_blocks"] == 1


def test_an_unknown_subtype_is_not_printed(tmp_path):
    src = tmp_path / "in.json"
    src.write_text(json.dumps([{"type": "result", "subtype": "error_MADE-UP\nx=y",
                                "is_error": True}]))
    done = run_cli("check-agent", "--exec-file", str(src), "--round", "0",
                   "--out-dir", str(tmp_path))
    assert done.returncode == 1 and "MADE-UP" not in done.stdout
