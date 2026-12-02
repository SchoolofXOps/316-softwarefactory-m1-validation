"""The stop controls that sit outside the model (Module 11).

No model, no Docker, no network. The stream files are written here in the shape the agent CLI
writes with --output-format stream-json (see the recorded runs of Modules 3 and 5).
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

FACTORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FACTORY))
import stop_controls  # noqa: E402

SCRIPT = str(FACTORY / "stop_controls.py")


def run_cli(*args):
    return subprocess.run(
        [sys.executable, "-I", SCRIPT, *args], capture_output=True, text=True, timeout=30
    )


def assistant(msg_id, tools=(), inp=2, out=10, cache_read=1000, cache_new=100):
    content = [
        {"type": "tool_use", "id": f"toolu_{msg_id}_{i}", "name": name, "input": {}}
        for i, name in enumerate(tools)
    ]
    return {
        "type": "assistant",
        "message": {
            "id": f"msg_{msg_id}",
            "content": content or [{"type": "text", "text": "thinking about it"}],
            "usage": {
                "input_tokens": inp,
                "output_tokens": out,
                "cache_read_input_tokens": cache_read,
                "cache_creation_input_tokens": cache_new,
            },
        },
    }


def tool_error(tool_use_id, text):
    return {
        "type": "user",
        "message": {
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": tool_use_id,
                    "is_error": True,
                    "content": [{"type": "text", "text": text}],
                }
            ]
        },
    }


def write_stream(path, messages, tail=""):
    path.write_text("".join(json.dumps(m) + "\n" for m in messages) + tail)
    return path


# --- reading the stream ------------------------------------------------------------------------


def test_usage_counts_each_api_response_once_even_when_it_is_streamed_in_parts(tmp_path):
    # The CLI writes one line per content block; every line of one response repeats its usage.
    same = assistant("a", tools=["Read"])
    stream = write_stream(tmp_path / "s.jsonl", [same, same, assistant("b")])
    seen = stop_controls.read_stream(stream)
    assert seen["responses"] == 2
    assert seen["tokens"] == 2 * (2 + 10 + 1000 + 100)


def test_a_half_written_last_line_is_ignored_not_fatal(tmp_path):
    stream = write_stream(tmp_path / "s.jsonl", [assistant("a")], tail='{"type": "assis')
    assert stop_controls.read_stream(stream)["responses"] == 1
    assert stop_controls.read_stream(tmp_path / "missing.jsonl")["responses"] == 0


def test_tool_errors_are_keyed_by_tool_and_normalised_text(tmp_path):
    msgs = [
        assistant("a", tools=["Bash"]),
        tool_error("toolu_a_0", "ERROR: file not found: tests/test_x.py (took 0.31s) pid 4411"),
        assistant("b", tools=["Bash"]),
        tool_error("toolu_b_0", "ERROR: file not found: tests/test_x.py (took 0.29s) pid 4520"),
        assistant("c", tools=["Read"]),
        tool_error("toolu_c_0", "ERROR: file not found: tests/test_x.py (took 0.29s) pid 4520"),
    ]
    seen = stop_controls.read_stream(write_stream(tmp_path / "s.jsonl", msgs))
    counts = sorted(seen["errors"].values(), reverse=True)
    assert counts == [2, 1]  # same text from another tool is another error


# --- check: during a run -----------------------------------------------------------------------


def repeated(n):
    msgs = []
    for i in range(n):
        msgs += [
            assistant(str(i), tools=["Bash"]),
            tool_error(f"toolu_{i}_0", f"ERROR: not found (attempt {i}, 0.{i}s)"),
        ]
    return msgs


def test_the_same_error_three_times_stops_the_run_and_twice_does_not(tmp_path):
    two = write_stream(tmp_path / "two.jsonl", repeated(2))
    three = write_stream(tmp_path / "three.jsonl", repeated(3))
    assert stop_controls.check(two, repeat=3)["stop"] is False
    verdict = stop_controls.check(three, repeat=3)
    assert verdict["stop"] is True and verdict["control"] == "repeated_error"
    assert verdict["count"] == 3 and verdict["tool"] == "Bash"


def test_the_stop_record_never_holds_the_error_text(tmp_path):
    msgs = []
    for i in range(3):
        msgs += [
            assistant(str(i), tools=["Bash"]),
            tool_error(f"toolu_{i}_0", "MADE-UP-SECRET-LOOKING-TEXT failed"),
        ]
    stream = write_stream(tmp_path / "s.jsonl", msgs)
    done = run_cli("check", "--stream", str(stream), "--repeat", "3")
    assert done.returncode == 3
    assert "MADE-UP" not in done.stdout + done.stderr
    record = json.loads(done.stdout)
    assert set(record) <= {
        "stop",
        "control",
        "why",
        "count",
        "tool",
        "tokens",
        "ceiling",
        "error_key",
        "responses",
    }


def test_the_usage_ceiling_stops_the_run_when_reached(tmp_path):
    stream = write_stream(tmp_path / "s.jsonl", [assistant("a"), assistant("b")])  # 2224 tokens
    assert stop_controls.check(stream, ceiling=5000)["stop"] is False
    verdict = stop_controls.check(stream, ceiling=2000)
    assert verdict["stop"] is True and verdict["control"] == "usage_ceiling"
    assert verdict["tokens"] == 2224 and verdict["ceiling"] == 2000
    assert stop_controls.check(stream, ceiling=0)["stop"] is False  # 0 means no ceiling


def test_a_kill_switch_file_that_appears_during_the_run_stops_it(tmp_path):
    stream = write_stream(tmp_path / "s.jsonl", [assistant("a")])
    switch = tmp_path / "STOP"
    assert stop_controls.check(stream, kill_files=[switch])["stop"] is False
    switch.write_text("")
    verdict = stop_controls.check(stream, kill_files=[switch])
    assert verdict["stop"] is True and verdict["control"] == "kill_switch"


def test_check_cli_exit_codes(tmp_path):
    stream = write_stream(tmp_path / "s.jsonl", repeated(1))
    assert run_cli("check", "--stream", str(stream)).returncode == 0
    stream = write_stream(tmp_path / "s.jsonl", repeated(3))
    assert run_cli("check", "--stream", str(stream)).returncode == 3  # repeat defaults to 3
    assert run_cli("check").returncode == 2


# --- preflight: before every run ---------------------------------------------------------------


def ledger_with(tmp_path, *records):
    path = tmp_path / "ledger.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    return path


def rec(task="7", exit_code=0, tokens=1000, **extra):
    return {"task": task, "exit_code": exit_code, "tokens": {"total": tokens}, **extra}


def test_preflight_passes_with_nothing_set(tmp_path):
    assert stop_controls.preflight(task="7")["ok"] is True


@pytest.mark.parametrize("value", ["on", "1", "true", "stop", "anything at all"])
def test_preflight_refuses_when_the_kill_switch_value_is_set(value):
    verdict = stop_controls.preflight(task="7", kill_switch=value)
    assert verdict["ok"] is False and verdict["control"] == "kill_switch"


@pytest.mark.parametrize("value", ["", "off", "OFF", "0", "false", "  "])
def test_preflight_treats_an_empty_or_off_value_as_no_kill_switch(value):
    assert stop_controls.preflight(task="7", kill_switch=value)["ok"] is True


def test_preflight_refuses_when_a_kill_switch_file_exists(tmp_path):
    present, absent = tmp_path / "STOP", tmp_path / "NOPE"
    assert stop_controls.preflight(task="7", kill_files=[absent])["ok"] is True
    present.write_text("")
    verdict = stop_controls.preflight(task="7", kill_files=[absent, present])
    assert verdict["ok"] is False and verdict["control"] == "kill_switch"
    assert str(tmp_path) not in verdict["why"]  # no local path in the record


def test_the_circuit_breaker_opens_after_n_failed_runs_in_a_row(tmp_path):
    two = ledger_with(tmp_path, rec(exit_code=0), rec(exit_code=1), rec(exit_code=124))
    assert stop_controls.preflight(task="8", ledger=two, breaker=3)["ok"] is True
    three = ledger_with(
        tmp_path, rec(exit_code=0), rec(exit_code=1), rec(exit_code=124), rec(exit_code=3, task="9")
    )
    verdict = stop_controls.preflight(task="8", ledger=three, breaker=3)
    assert verdict["ok"] is False and verdict["control"] == "circuit_breaker"


def test_a_success_or_a_reset_closes_the_breaker(tmp_path):
    fails = [rec(exit_code=1)] * 3
    assert (
        stop_controls.preflight(task="1", ledger=ledger_with(tmp_path, *fails, rec()), breaker=3)[
            "ok"
        ]
        is True
    )
    path = ledger_with(tmp_path, *fails)
    assert run_cli("reset", "--ledger", str(path)).returncode == 0
    assert stop_controls.preflight(task="1", ledger=path, breaker=3)["ok"] is True
    assert stop_controls.preflight(task="1", ledger=path, breaker=0)["ok"] is True  # 0 = off


def test_the_task_ceiling_refuses_the_next_round_of_the_same_task(tmp_path):
    path = ledger_with(
        tmp_path,
        rec(task="7", tokens=6000),
        rec(task="8", tokens=90000),
        rec(task="7", tokens=5000),
    )
    assert stop_controls.preflight(task="7", ledger=path, task_ceiling=20000)["ok"] is True
    verdict = stop_controls.preflight(task="7", ledger=path, task_ceiling=11000)
    assert verdict["ok"] is False and verdict["control"] == "usage_ceiling"
    assert verdict["tokens"] == 11000
    assert stop_controls.preflight(task="9", ledger=path, task_ceiling=11000)["ok"] is True


def test_a_ledger_that_cannot_be_read_refuses_rather_than_guessing(tmp_path):
    path = tmp_path / "ledger.jsonl"
    path.write_text("not json\n")
    verdict = stop_controls.preflight(task="7", ledger=path, breaker=3)
    assert verdict["ok"] is False and verdict["control"] == "ledger_unreadable"
    assert stop_controls.preflight(task="7", ledger=tmp_path / "none.jsonl", breaker=3)["ok"]


def test_preflight_cli(tmp_path):
    switch = tmp_path / "STOP"
    switch.write_text("")
    done = run_cli("preflight", "--task", "7", "--kill-file", str(switch))
    assert done.returncode == 2 and json.loads(done.stdout)["control"] == "kill_switch"
    assert run_cli("preflight", "--task", "7", "--kill-switch", "off").returncode == 0


# --- append: the run record of one call -------------------------------------------------------


def test_append_writes_one_record_per_call_from_the_execution_file(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    msgs = [
        {"type": "system", "subtype": "init", "model": "made-up-model-1"},
        assistant("a", tools=["Read", "Bash"]),
        assistant("b", tools=["Edit"]),
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "num_turns": 3,
            "duration_ms": 4200,
            "total_cost_usd": 0.25,
            "usage": {
                "input_tokens": 4,
                "output_tokens": 40,
                "cache_read_input_tokens": 2000,
                "cache_creation_input_tokens": 300,
            },
        },
    ]
    (out / "execution.json").write_text(json.dumps(msgs))
    (out / "sandbox-run.json").write_text(json.dumps({"wall_seconds": 6, "timed_out": 0}))
    (out / "stop.json").write_text(json.dumps({"stop": True, "control": "usage_ceiling"}))
    ledger = tmp_path / "ledger.jsonl"
    done = run_cli(
        "append",
        "--ledger",
        str(ledger),
        "--task",
        "7",
        "--out",
        str(out),
        "--exit-code",
        "3",
        "--commit",
        "a" * 40,
    )
    assert done.returncode == 0, done.stderr
    record = json.loads(ledger.read_text().splitlines()[-1])
    assert record["task"] == "7" and record["exit_code"] == 3
    assert record["stopped_by"] == "usage_ceiling"
    assert record["turns"] == 3 and record["tool_calls"] == 3
    assert record["tool_calls_by_name"] == {"Read": 1, "Bash": 1, "Edit": 1}
    assert record["tokens"]["total"] == 2344 and record["cost_reported_usd"] == 0.25
    assert record["model"] == "made-up-model-1" and record["wall_seconds"] == 6
    assert record["commit"] == "a" * 40 and "at" in record


# --- forged numbers from inside the sandbox (security review H1) -------------------------------
# The stream is written inside the container, so every number in it can be forged. A forged number
# may raise the count or stop the run. It must never lower the count or switch a ceiling off.

NAN_LINE = (
    '{"type":"assistant","message":{"id":"msg_forged","usage":{"input_tokens":NaN}}}\n'
)


def test_h1a_a_nan_line_does_not_switch_the_ceiling_off(tmp_path):
    stream = write_stream(
        tmp_path / "s.jsonl", [assistant("a"), assistant("b")], tail=NAN_LINE
    )
    verdict = stop_controls.check(stream, ceiling=2000)
    assert verdict["stop"] is True
    assert verdict["control"] == "usage_ceiling"
    cli = run_cli("check", "--stream", str(stream), "--ceiling", "2000")
    assert cli.returncode == 3
    assert "NaN" not in cli.stdout


def test_h1a_infinity_and_huge_values_stop_the_run_when_a_ceiling_is_set(tmp_path):
    for bad in ("Infinity", "-Infinity", "1e999", str(10**30)):
        text = (
            '{"type":"assistant","message":{"id":"msg_x","usage":{"output_tokens":%s}}}\n' % bad
        )
        stream = tmp_path / f"s-{abs(hash(bad))}.jsonl"
        stream.write_text(json.dumps(assistant("a")) + "\n" + text)
        assert stop_controls.check(stream, ceiling=10**12)["stop"] is True, bad


def test_h1b_a_negative_value_cannot_lower_the_count(tmp_path):
    forged = assistant("neg")
    forged["message"]["usage"]["input_tokens"] = -1_000_000
    stream = write_stream(tmp_path / "s.jsonl", [assistant("a"), assistant("b"), forged])
    seen = stop_controls.read_stream(stream)
    assert seen["tokens"] >= 2 * (2 + 10 + 1000 + 100)
    assert stop_controls.check(stream, ceiling=5000)["stop"] is True  # fail closed


def test_h1b_a_fractional_or_text_value_is_not_a_count(tmp_path):
    for bad in (1.5, "9", True, None, [1]):
        forged = assistant("odd")
        forged["message"]["usage"]["output_tokens"] = bad
        stream = write_stream(tmp_path / "s.jsonl", [assistant("a"), forged])
        if bad is None:
            continue  # a missing number is not a forged one
        assert stop_controls.check(stream, ceiling=10**6)["stop"] is True, bad


def test_h1c_a_repeated_response_id_cannot_lower_the_count(tmp_path):
    zero = assistant("a", inp=0, out=0, cache_read=0, cache_new=0)
    stream = write_stream(tmp_path / "s.jsonl", [assistant("a"), zero])
    assert stop_controls.read_stream(stream)["tokens"] == 2 + 10 + 1000 + 100
    # and a later, larger repeat raises it
    big = assistant("a", inp=5000, out=0, cache_read=0, cache_new=0)
    stream = write_stream(tmp_path / "s2.jsonl", [assistant("a"), big])
    assert stop_controls.read_stream(stream)["tokens"] == 5000 + 10 + 1000 + 100


def test_h1d_a_result_with_nan_is_recorded_strictly_and_refused_by_the_task_ceiling(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "execution.json").write_text(
        '[{"type":"result","subtype":"success","is_error":false,'
        '"usage":{"input_tokens":NaN,"output_tokens":5}}]'
    )
    ledger = tmp_path / "ledger.jsonl"
    stop_controls.append(str(ledger), "7", out, 0)
    text = ledger.read_text()

    def refuse(constant):
        raise ValueError(constant)

    record = json.loads(text, parse_constant=refuse)  # strict JSON: no NaN in the ledger
    assert record["tokens"]["total"] is None
    verdict = stop_controls.preflight("7", ledger=str(ledger), task_ceiling=1000)
    assert verdict["ok"] is False
    assert verdict["control"] in ("usage_ceiling", "ledger_unreadable")


def test_h1d_a_ledger_with_a_non_finite_or_negative_total_is_unreadable(tmp_path):
    for bad in ('NaN', '-5', '1.5', '"9"'):
        ledger = tmp_path / "l.jsonl"
        ledger.write_text('{"task":"7","exit_code":0,"tokens":{"total":%s}}\n' % bad)
        verdict = stop_controls.preflight("7", ledger=str(ledger), task_ceiling=1000)
        assert verdict["ok"] is False, bad
        assert verdict["control"] == "ledger_unreadable", bad


def test_h1e_a_list_typed_id_still_leaves_one_ledger_line_with_the_exit_code(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    forged = assistant("a")
    forged["message"]["id"] = ["not", "a", "string"]
    (out / "execution.json").write_text(json.dumps([forged]))
    ledger = tmp_path / "ledger.jsonl"
    stop_controls.append(str(ledger), "7", out, 3)
    lines = ledger.read_text().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["exit_code"] == 3


def test_h1e_append_falls_back_to_host_known_values_when_the_record_cannot_be_built(
    tmp_path, monkeypatch
):
    out = tmp_path / "out"
    out.mkdir()
    (out / "sandbox-run.json").write_text('{"wall_seconds": 12}')

    def boom(_messages):
        raise RuntimeError("cannot read")

    monkeypatch.setattr(stop_controls.run_state, "round_record", boom)
    ledger = tmp_path / "ledger.jsonl"
    stop_controls.append(str(ledger), "7", out, 1)
    record = json.loads(ledger.read_text())
    assert record["exit_code"] == 1 and record["task"] == "7"
    assert record["tokens"] is None and record["record_error"] is True


def test_h1e_a_failed_call_with_unknown_tokens_counts_against_the_task_ceiling(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text(
        '{"task":"7","exit_code":1,"tokens":null,"record_error":true}\n'
    )
    verdict = stop_controls.preflight("7", ledger=str(ledger), task_ceiling=1000)
    assert verdict["ok"] is False and verdict["control"] == "usage_ceiling"
    # with no task ceiling there is nothing to enforce
    assert stop_controls.preflight("7", ledger=str(ledger))["ok"] is True
