"""Module 11: what is recorded for every run, built on run_state.py (Module 9).

The record holds numbers, ids and fixed words only. The model id field is kept for the record;
nothing here prints it.
"""

import json
import subprocess
import sys
from pathlib import Path

FACTORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FACTORY))
import evidence  # noqa: E402
import run_state  # noqa: E402

TREE = "c" * 40


def stream(model="made-up-model-1", cost=0.5, session="11111111-2222-3333-4444-555555555555"):
    return [
        {"type": "system", "subtype": "init", "model": model, "cwd": "/work"},
        {
            "type": "assistant",
            "message": {
                "id": "m1",
                "content": [
                    {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "x"}},
                    {"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "ls"}},
                ],
                "usage": {"input_tokens": 1},
            },
        },
        {
            "type": "assistant",
            "message": {
                "id": "m1",
                "content": [
                    {"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "ls"}}
                ],
            },
        },
        {
            "type": "assistant",
            "message": {
                "id": "m2",
                "content": [{"type": "tool_use", "id": "t3", "name": "MADE-UP-TOOL", "input": {}}],
            },
        },
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "num_turns": 4,
            "duration_ms": 9000,
            "total_cost_usd": cost,
            "session_id": session,
            "result": "done",
            "usage": {
                "input_tokens": 10,
                "output_tokens": 200,
                "cache_read_input_tokens": 5000,
                "cache_creation_input_tokens": 700,
                "server_tool_use": {"x": 1},
            },
        },
    ]


def test_slim_keeps_tokens_tool_calls_and_the_model_id_and_still_no_text():
    kept = run_state.slim(stream())
    result = kept[-1]
    assert result["type"] == "result"
    assert result["usage"] == {
        "input_tokens": 10,
        "output_tokens": 200,
        "cache_read_input_tokens": 5000,
        "cache_creation_input_tokens": 700,
    }
    # one call per tool_use id, a repeated line of the same response is not counted twice
    assert result["tool_calls"] == 3
    assert result["tool_calls_by_name"] == {"Read": 1, "Bash": 1, "other": 1}
    assert result["model"] == "made-up-model-1"
    text = json.dumps(kept)
    assert "MADE-UP-TOOL" not in text and "/work" not in text and '"ls"' not in text


def test_a_model_field_that_is_not_a_plain_id_is_dropped():
    for bad in ("Made Up\nModel", "x" * 80, 7, "a/b"):
        assert run_state.slim(stream(model=bad))[-1]["model"] is None


def test_round_record_from_a_slim_file_and_from_a_raw_stream_agree():
    raw = run_state.round_record(stream())
    slim = run_state.round_record(run_state.slim(stream()))
    assert raw == slim
    assert raw["turns"] == 4 and raw["duration_s"] == 9.0 and raw["tool_calls"] == 3
    assert raw["tokens"] == {
        "input": 10,
        "output": 200,
        "cache_read": 5000,
        "cache_creation": 700,
        "total": 5910,
    }
    assert raw["cost_reported_usd"] == 0.5 and raw["is_error"] is False


def test_round_record_says_not_recorded_with_none_not_zero():
    record = run_state.round_record([{"type": "system", "subtype": "init"}])
    assert record["turns"] is None and record["tokens"]["total"] is None
    assert record["cost_reported_usd"] is None and record["is_error"] is True


def write(folder, name, data):
    (folder / name).write_text(json.dumps(data))


def build_run(folder, rounds=1, stopped=None):
    write(
        folder,
        "meta.json",
        {
            "repository": "OWNER/REPO",
            "issue_number": 9,
            "run_id": "123",
            "base_sha": "a" * 40,
            "acceptance": "none",
            "max_rounds": 2,
        },
    )
    session = "11111111-2222-3333-4444-555555555555"
    for n in range(rounds):
        # a resumed session reports its running cost: 0.5, then 0.8
        write(folder, f"exec-{n}.json", run_state.slim(stream(cost=0.5 + 0.3 * n, session=session)))
        (folder / f"agent-{n}").mkdir()
        write(folder / f"agent-{n}", "sandbox-run.json", {"wall_seconds": 12 + n, "timed_out": 0})
    if stopped:
        write(folder / f"agent-{rounds - 1}", "stop.json", {"stop": True, "control": stopped})
    write(folder, "outcome.json", {"outcome": "pr_ready", "rounds_used": rounds - 1, "tree": TREE})


def test_record_names_ticket_commit_task_model_and_outcome(tmp_path):
    build_run(tmp_path, rounds=2)
    record = run_state.record(tmp_path)
    assert record["schema"] == "factory-run-record/1"
    assert record["ticket"] == 9 and record["commit"] == "a" * 40 and record["tree"] == TREE
    assert record["task"] == "issue-9" and record["run_id"] == "123"
    assert record["outcome"] == "pr_ready" and record["rounds_used"] == 1
    assert record["model"] == "made-up-model-1"
    assert [r["round"] for r in record["rounds"]] == [0, 1]
    assert record["rounds"][1]["wall_seconds"] == 13


def test_record_totals_use_each_rounds_share_of_a_resumed_sessions_cost(tmp_path):
    build_run(tmp_path, rounds=2)
    record = run_state.record(tmp_path)
    assert record["rounds"][1]["cost_reported_usd"] == 0.8
    assert abs(record["rounds"][1]["cost_share_usd"] - 0.3) < 1e-9
    assert abs(record["totals"]["cost_reported_usd"] - 0.8) < 1e-9
    assert record["totals"]["turns"] == 8 and record["totals"]["tool_calls"] == 6
    assert "estimate" in record["cost_note"]


def test_record_carries_the_control_that_stopped_a_round(tmp_path):
    build_run(tmp_path, rounds=1, stopped="repeated_error")
    assert run_state.record(tmp_path)["rounds"][0]["stopped_by"] == "repeated_error"


def test_decide_writes_outcome_json_and_record_cli_writes_the_file(tmp_path):
    write(tmp_path, "check-0.json", {"is_error": False})
    write(tmp_path, "paths-0.json", {"ok": True, "changed": ["app/a.py"], "tree": TREE})
    write(tmp_path, "gates-0.json", {"passed": True, "round": 0, "tree": TREE, "gates": []})
    cli = [sys.executable, "-I", str(FACTORY / "run_state.py")]
    done = subprocess.run(
        [*cli, "decide", "--out-dir", str(tmp_path), "--round", "0"], capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr
    assert json.loads((tmp_path / "outcome.json").read_text())["outcome"] == "pr_ready"
    out = tmp_path / "run-record.json"
    done = subprocess.run(
        [*cli, "record", "--run-dir", str(tmp_path), "--out", str(out)],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(out.read_text())["outcome"] == "pr_ready"


def test_check_agent_names_a_control_that_stopped_the_round(tmp_path):
    agent = tmp_path / "agent-0"
    agent.mkdir()
    write(agent, "execution.json", [{"type": "system", "subtype": "init"}])
    write(agent, "stop.json", {"stop": True, "control": "repeated_error", "count": 3})
    ok, text = run_state.check_agent(str(agent / "execution.json"), 0, tmp_path)
    assert ok is False and "repeated_error" in text
    check = json.loads((tmp_path / "check-0.json").read_text())
    assert check["stopped_by"] == "repeated_error"
    assert run_state.decide(tmp_path, 0)["outcome"] == "stopped"


def test_an_unknown_control_name_is_not_echoed(tmp_path):
    agent = tmp_path / "agent-0"
    agent.mkdir()
    write(agent, "execution.json", [{"type": "system", "subtype": "init"}])
    write(agent, "stop.json", {"stop": True, "control": "MADE-UP\nx"})
    run_state.check_agent(str(agent / "execution.json"), 0, tmp_path)
    assert json.loads((tmp_path / "check-0.json").read_text())["stopped_by"] == "other"


def test_the_evidence_block_still_reads_a_slim_file_with_the_new_fields(tmp_path):
    build_run(tmp_path, rounds=1)
    text = evidence.build(tmp_path)
    assert "| 0 | 4 |" in text
