"""What Module 11 changes in the implementer workflow: telemetry, the run record and the stop
controls, checked the way a reviewer would otherwise check them by eye.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "factory"))
import permissions_check  # noqa: E402
import status_text  # noqa: E402
import stop_controls  # noqa: E402

DIR = Path(os.environ.get("FACTORY_WORKFLOWS_DIR", ROOT / ".github" / "workflows"))
pytestmark = pytest.mark.skipif(
    not (DIR / "implementer.yml").exists(), reason="workflows are not installed"
)


def implementer():
    return yaml.safe_load((DIR / "implementer.yml").read_text())


def steps(job):
    return implementer()["jobs"][job]["steps"]


def step(job, sid):
    return next(s for s in steps(job) if s.get("id") == sid)


def test_every_agent_step_has_telemetry_the_ledger_and_both_ceilings():
    for sid in ("agent0", "agent1", "agent2"):
        run = step("build", sid)["run"]
        for flag in (
            "--telemetry",
            '--ledger "$RUNNER_TEMP/run/ledger.jsonl"',
            '--ceiling "$MAX_RUN_TOKENS"',
            '--task-ceiling "$MAX_TASK_TOKENS"',
        ):
            assert flag in run, (sid, flag)


def test_the_build_job_hands_the_kill_switch_to_the_wrapper_and_names_no_endpoint():
    env = implementer()["jobs"]["build"]["env"]
    assert env["FACTORY_KILL_SWITCH"] == "${{ vars.FACTORY_KILL_SWITCH }}"
    assert "MAX_RUN_TOKENS" in env and "MAX_TASK_TOKENS" in env
    text = (DIR / "implementer.yml").read_text()
    assert "OTEL_EXPORTER_OTLP_ENDPOINT" not in text  # telemetry never leaves for an endpoint


def test_the_stop_gate_runs_before_the_build_and_the_build_waits_for_it():
    wip = implementer()["jobs"]["wip"]
    gate = next(s for s in wip["steps"] if s.get("id") == "controls")
    assert "factory/stop_controls.py gate" in gate["run"]
    assert "--kill-file factory/STOP" in gate["run"]
    assert gate["env"]["KILL_SWITCH"] == "${{ vars.FACTORY_KILL_SWITCH }}"
    assert wip["permissions"] == {"contents": "read", "pull-requests": "read", "actions": "read"}
    assert wip["outputs"]["stopped"] == "${{ steps.controls.outputs.stopped }}"
    build_if = implementer()["jobs"]["build"]["if"]
    assert "needs.wip.outputs.stopped == 'false'" in build_if


def test_telemetry_and_the_run_record_leave_only_through_the_outbox_scan():
    names = [s.get("id") or s.get("name") for s in steps("build")]
    record = names.index("record")
    scan = names.index("telemetry_scan")
    outbox = names.index("outbox")
    assert record < outbox and scan < outbox
    run = step("build", "outbox")["run"]
    for pattern in (
        "run-record.json",
        "ledger.jsonl",
        "'agent-*/telemetry/*.jsonl'",
        "'agent-*/stop.json'",
    ):
        assert pattern in run, pattern
    assert 'telemetry.py" scan' in step("build", "telemetry_scan")["run"]
    assert 'run_state.py" record' in step("build", "record")["run"]


def test_a_stopped_run_is_red_and_reported_as_stopped():
    fail = next(s for s in steps("build") if s.get("name", "").startswith("Fail the run"))
    assert "'stopped'" in fail["if"]
    report = next(s for s in steps("report") if s.get("name") == "Say what happened")["run"]
    assert 'OUTCOME" = "stopped"' in report and "kind=stopped" in report
    assert 'STOPPED" = "true"' in report and "kind=factory_stopped" in report


def test_status_text_has_the_two_new_kinds_and_says_how_to_restart():
    stopped = status_text.compose("stopped", "URL", text="repeated_error")
    assert "outside the model" in stopped
    off = status_text.compose("factory_stopped", "URL", reason="The kill switch is on.")
    assert "kill switch" in off.lower() and "FACTORY_KILL_SWITCH" in off


def test_the_changed_jobs_are_reviewed_entries_in_the_allowlist():
    allow = json.loads((ROOT / "factory" / "permissions-allowlist.json").read_text())
    text = (DIR / "implementer.yml").read_text()
    # wip only reads (it is not an allowlist entry); build holds the secret, report writes.
    assert "write" not in implementer()["jobs"]["wip"]["permissions"].values()
    for job in ("build", "report"):
        entry = next(
            e for e in allow["jobs"] if e["workflow"] == "implementer.yml" and e["job"] == job
        )
        assert entry["sha256"] == permissions_check.job_digest(text, job), job
    done = subprocess.run(
        [sys.executable, str(ROOT / "factory/permissions_check.py")],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert done.returncode == 0, done.stdout + done.stderr


# --- the gate on Actions: kill switch and breaker from the API's answers -----------------------


def runs(*conclusions):
    return [
        {"id": 100 + i, "conclusion": c, "head_sha": "s" * 40} for i, c in enumerate(conclusions)
    ]


def test_gate_kill_switch_variable_or_file_on_main(tmp_path):
    assert stop_controls.gate(kill_switch="on", runs=[], build_results={})["stopped"]
    stop = tmp_path / "STOP"
    stop.write_text("")
    assert stop_controls.gate(kill_files=[stop], runs=[], build_results={})["stopped"]
    assert not stop_controls.gate(kill_switch="off", runs=[], build_results={})["stopped"]


def test_gate_breaker_counts_failed_builds_on_this_commit_and_ignores_runs_that_built_nothing():
    newest_first = runs("failure", "success", "failure", "failure")
    builds = {100: "failure", 101: "skipped", 102: "failure", 103: "failure"}
    verdict = stop_controls.gate(runs=newest_first, build_results=builds, breaker=3)
    assert verdict["stopped"] and verdict["control"] == "circuit_breaker"
    builds[101] = "success"
    assert not stop_controls.gate(runs=newest_first, build_results=builds, breaker=3)["stopped"]
    assert not stop_controls.gate(runs=newest_first, build_results={100: "failure"}, breaker=0)[
        "stopped"
    ]


def test_gate_cli_writes_github_outputs_with_fixed_words(tmp_path):
    data = tmp_path / "runs.json"
    data.write_text(json.dumps({"runs": runs("failure"), "build_results": {"100": "failure"}}))
    out = tmp_path / "out"
    done = subprocess.run(
        [
            sys.executable,
            "-I",
            str(ROOT / "factory/stop_controls.py"),
            "gate",
            "--runs-json",
            str(data),
            "--kill-switch",
            "on",
            "--github-output",
            str(out),
        ],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    lines = out.read_text().splitlines()
    assert "stopped=true" in lines and any(x.startswith("text=") for x in lines)
