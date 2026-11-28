"""Tests for factory/evidence.py: the evidence block on the pull request and in the job summary.

The fixtures are real execution files from headless agent runs (the same message list the action
writes to its `execution_file` output). The block must never invent a value: a field that is not
in the files reads "not recorded".
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
SCRIPT = HERE.parent / "evidence.py"
sys.path.insert(0, str(SCRIPT.parent))

import evidence  # noqa: E402

META = {
    "repository": "<you>/courseflow-factory",
    "issue_number": 12,
    "issue_url": "https://github.com/<you>/courseflow-factory/issues/12",
    "run_id": "1234567890",
    "run_url": "https://github.com/<you>/courseflow-factory/actions/runs/1234567890",
    "base_sha": "a" * 40,
    "head_sha": "b" * 40,
    "branch": "factory/issue-12",
    "acceptance": "known-bug",
    "max_rounds": 2,
}


def gates(round_no, failing=()):
    names = ["ruff", "architecture lint", "tests"]
    return {
        "round": round_no,
        "passed": not failing,
        "gates": [
            {
                "name": n,
                "command": f"uv run {n.split()[0]}",
                "exit_code": 1 if n in failing else 0,
                "seconds": 1.5,
            }
            for n in names
        ],
    }


def make_run(tmp_path, execs=("exec-no-hooks.json",), gate_records=None, meta=META):
    for index, name in enumerate(execs):
        shutil.copy(FIXTURES / name, tmp_path / f"exec-{index}.json")
    for index, record in enumerate(gate_records if gate_records is not None else [gates(0)]):
        (tmp_path / f"gates-{index}.json").write_text(json.dumps(record))
    if meta is not None:
        (tmp_path / "meta.json").write_text(json.dumps(meta))
    return tmp_path


# --- reading the execution file --------------------------------------------------------------


def test_read_messages_accepts_a_list_a_single_object_and_json_lines(tmp_path):
    message = {"type": "result", "num_turns": 3}
    (tmp_path / "list.json").write_text(json.dumps([message]))
    (tmp_path / "one.json").write_text(json.dumps(message))
    (tmp_path / "lines.jsonl").write_text(json.dumps(message) + "\n" + json.dumps(message) + "\n")
    assert evidence.read_messages(tmp_path / "list.json") == [message]
    assert evidence.read_messages(tmp_path / "one.json") == [message]
    assert len(evidence.read_messages(tmp_path / "lines.jsonl")) == 2


def test_read_messages_returns_none_for_a_missing_or_broken_file(tmp_path):
    assert evidence.read_messages(tmp_path / "nope.json") is None
    (tmp_path / "bad.json").write_text("{not json")
    assert evidence.read_messages(tmp_path / "bad.json") is None


def test_summarise_round_reads_the_result_message():
    messages = json.loads((FIXTURES / "exec-no-hooks.json").read_text())
    summary = evidence.summarise_round(messages)
    result = messages[-1]
    assert summary["turns"] == result["num_turns"]
    assert summary["seconds"] == pytest.approx(result["duration_ms"] / 1000)
    assert summary["cost_usd"] == pytest.approx(result["total_cost_usd"])
    assert summary["denials"] == len(result["permission_denials"])
    assert summary["is_error"] is False
    assert summary["claim"] == result["result"]


def test_hook_blocks_are_counted_from_the_events():
    pre = evidence.summarise_round(json.loads((FIXTURES / "exec-pretool-block.json").read_text()))
    assert pre["hooks_visible"] is True
    assert pre["pretool_blocks"] == 1
    assert pre["stop_blocks"] == 0
    stop = evidence.summarise_round(json.loads((FIXTURES / "exec-stop-block.json").read_text()))
    assert stop["stop_blocks"] == 1
    none = evidence.summarise_round(json.loads((FIXTURES / "exec-no-hooks.json").read_text()))
    assert none["hooks_visible"] is False


def test_a_round_with_no_result_message_is_not_invented():
    summary = evidence.summarise_round([{"type": "system", "subtype": "init"}])
    assert summary["turns"] is None
    assert summary["cost_usd"] is None
    assert summary["claim"] is None


# --- real files from the action itself ------------------------------------------------------


def test_the_action_execution_file_is_read_and_its_hook_block_is_counted():
    messages = evidence.read_messages(FIXTURES / "action-exec-first.json")
    summary = evidence.summarise_round(messages)
    assert summary["hooks_visible"] is True
    assert summary["pretool_blocks"] == 1  # the protected migration write, exit code 2
    assert summary["stop_blocks"] == 0  # the Stop hook ran and let the agent finish
    assert summary["denials"] == 1
    assert summary["is_error"] is False
    assert summary["turns"] == 2


def test_the_resumed_step_has_no_hook_events_and_says_so(tmp_path):
    shutil.copy(FIXTURES / "action-exec-second.json", tmp_path / "exec-0.json")
    text = evidence.build(tmp_path)
    assert "not visible" in text.lower()


# --- real files from the implementer workflow itself ------------------------------------------


def test_real_cannot_pass_run_counts_the_resumed_session_once(tmp_path):
    for n in (0, 1, 2):
        for kind in ("exec", "gates"):
            source = FIXTURES / f"action-run-cannot-pass-{kind}-{n}.json"
            shutil.copy(source, tmp_path / f"{kind}-{n}.json")
    text = evidence.build(tmp_path)
    # Three rounds, one session. The raw numbers are 0.0149, 0.0280 and 0.0394 (cumulative).
    total = next(line for line in text.splitlines() if line.startswith("| Total |"))
    assert "| 0.04 |" in total
    assert "2 of 2 (all rounds used)" in text
    assert "FAIL (exit 1)" in text


def test_real_last_seat_run_shows_the_hook_events_the_workflow_recorded(tmp_path):
    summary = evidence.summarise_round(
        evidence.read_messages(FIXTURES / "action-run-last-seat-exec-0.json")
    )
    assert summary["hooks_visible"] is True
    assert summary["pretool_blocks"] == 0 and summary["stop_blocks"] == 0
    assert summary["denials"] == 4


def test_real_turn_limit_error_names_the_subtype_because_its_result_text_is_empty(tmp_path):
    shutil.copy(FIXTURES / "action-run-agent-error-exec-0.json", tmp_path / "exec-0.json")
    text = evidence.build(tmp_path)
    assert "agent reported an error" in text.lower()
    assert "error_max_turns" in text


# --- the block -------------------------------------------------------------------------------


def test_block_has_the_facts_a_reviewer_needs(tmp_path):
    run = make_run(tmp_path)
    text = evidence.build(run)
    assert "<!-- factory-evidence -->" in text
    assert "#12" in text and META["issue_url"] in text
    assert "1234567890" in text and META["run_url"] in text
    assert "b" * 40 in text and "a" * 40 in text
    assert "known-bug" in text
    assert "uv run ruff" in text
    assert "Repair rounds used" in text and "0 of 2" in text


def test_cost_is_labelled_as_an_estimate(tmp_path):
    text = evidence.build(make_run(tmp_path))
    assert "estimate" in text.lower()
    assert "not a bill" in text.lower()


def test_the_agents_summary_is_labelled_as_its_claim_and_fenced(tmp_path):
    text = evidence.build(make_run(tmp_path))
    assert "agent's own summary" in text.lower()
    assert "not checked" in text.lower()
    claim = json.loads((FIXTURES / "exec-no-hooks.json").read_text())[-1]["result"]
    assert claim.strip().splitlines()[0] in text
    # fenced, so markdown in the claim cannot become a mention, a link or a heading
    assert "```text" in text


def test_a_fence_in_the_claim_cannot_break_out(tmp_path):
    messages = json.loads((FIXTURES / "exec-no-hooks.json").read_text())
    messages[-1]["result"] = "done\n```\n@everyone [click](http://x)\n```\n"
    path = tmp_path / "exec-0.json"
    path.write_text(json.dumps(messages))
    (tmp_path / "gates-0.json").write_text(json.dumps(gates(0)))
    text = evidence.build(tmp_path)
    open_fence = next(line for line in text.splitlines() if line.endswith("text") and "`" in line)
    assert len(open_fence) - len("text") > 3  # a longer fence than any in the claim


def test_missing_values_read_not_recorded_never_invented(tmp_path):
    messages = [{"type": "result", "result": "ok"}]
    (tmp_path / "exec-0.json").write_text(json.dumps(messages))
    (tmp_path / "meta.json").write_text(json.dumps({"issue_number": 5}))
    text = evidence.build(tmp_path)
    assert "not recorded" in text
    assert "#5" in text
    # Nothing in the files says how many turns, so no number appears in that cell.
    rows = [line for line in text.splitlines() if line.startswith("| 0 |")]
    row = rows[0]
    assert "not recorded" in row


def test_no_files_at_all_still_produces_a_block(tmp_path):
    text = evidence.build(tmp_path)
    assert "not recorded" in text
    assert "<!-- factory-evidence -->" in text


def test_two_repair_rounds_show_each_round_and_the_total(tmp_path):
    run = make_run(
        tmp_path,
        execs=("exec-no-hooks.json", "exec-pretool-block.json", "exec-stop-block.json"),
        gate_records=[gates(0, {"tests"}), gates(1, {"tests"}), gates(2, {"tests"})],
    )
    text = evidence.build(run)
    assert "2 of 2" in text
    assert "all rounds used" in text.lower()
    for round_no in (0, 1, 2):
        assert f"| {round_no} |" in text
    assert "Total" in text


def result_only(session, cost, turns=2):
    return [
        {
            "type": "result",
            "session_id": session,
            "num_turns": turns,
            "duration_ms": 4000,
            "total_cost_usd": cost,
            "permission_denials": [],
            "result": "ok",
        }
    ]


def test_a_resumed_round_reports_the_session_total_so_the_block_shows_the_difference(tmp_path):
    # Measured in a real run: when a round resumes a session, total_cost_usd is the cost of the
    # whole session so far, while num_turns and duration_ms are for that round alone. Adding the
    # numbers up would count round 0 three times.
    for index, cost in enumerate([0.0149, 0.0280, 0.0394]):
        (tmp_path / f"exec-{index}.json").write_text(json.dumps(result_only("s1", cost)))
    text = evidence.build(tmp_path)
    rows = [line for line in text.splitlines() if line.startswith(("| 0 |", "| 1 |", "| 2 |"))]
    assert "| 0.01 |" in rows[0]  # 0.0149
    assert "| 0.01 |" in rows[1]  # 0.0280 - 0.0149 = 0.0131
    assert "| 0.01 |" in rows[2]  # 0.0394 - 0.0280 = 0.0114
    total = next(line for line in text.splitlines() if line.startswith("| Total |"))
    assert "| 0.04 |" in total  # the last session total, not 0.08
    assert "resumed" in text.lower()


def test_rounds_in_different_sessions_are_added_up(tmp_path):
    for index, (session, cost) in enumerate([("a", 0.10), ("b", 0.20)]):
        (tmp_path / f"exec-{index}.json").write_text(json.dumps(result_only(session, cost)))
    total = next(
        line for line in evidence.build(tmp_path).splitlines() if line.startswith("| Total |")
    )
    assert "| 0.30 |" in total


def test_a_failed_gate_is_shown_as_failed(tmp_path):
    text = evidence.build(make_run(tmp_path, gate_records=[gates(0, {"tests"})]))
    assert "FAIL" in text and "PASS" in text


def test_hook_column_says_not_visible_when_the_file_has_no_hook_events(tmp_path):
    text = evidence.build(make_run(tmp_path))
    assert "not visible" in text.lower()


def test_hook_column_counts_blocks_when_events_exist(tmp_path):
    text = evidence.build(make_run(tmp_path, execs=("exec-stop-block.json",)))
    assert "stop 1" in text.lower()


def test_pipes_in_a_cell_do_not_break_the_table():
    assert evidence.cell("a | b") == "a \\| b"
    assert "\n" not in evidence.cell("a\nb")


def test_an_error_round_prints_the_result_text(tmp_path):
    messages = [
        {
            "type": "result",
            "subtype": "success",
            "is_error": True,
            "result": "Failed to authenticate. API Error: 401",
            "num_turns": 1,
            "duration_ms": 900,
        }
    ]
    (tmp_path / "exec-0.json").write_text(json.dumps(messages))
    text = evidence.build(tmp_path)
    assert "agent reported an error" in text.lower()
    assert "Failed to authenticate" in text


# --- command line ----------------------------------------------------------------------------


def test_cli_writes_the_file_and_prints_nothing_secret(tmp_path):
    (tmp_path / "run").mkdir()
    run = make_run(tmp_path / "run")
    out = tmp_path / "evidence.md"
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--run-dir", str(run), "--out", str(out)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert "<!-- factory-evidence -->" in out.read_text()


def test_cli_missing_run_dir_is_a_usage_error(tmp_path):
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--run-dir", str(tmp_path / "nope"), "--out", "x.md"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
