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
    # wip only reads, but it is the control (kill switch, breaker), so it is an entry too (L8).
    assert "write" not in implementer()["jobs"]["wip"]["permissions"].values()
    for job in ("wip", "build", "report"):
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


# --- every agent call carries the same controls (security review M3) --------------------------


def agent_calls():
    """(workflow, job, step id, run text) for every call of `sandbox.sh agent` in every workflow."""
    found = []
    for path in sorted(DIR.glob("*.yml")):
        document = yaml.safe_load(path.read_text())
        for job_id, job in (document.get("jobs") or {}).items():
            for item in job.get("steps") or []:
                run = item.get("run") or ""
                if 'sandbox.sh" agent' in run or "sandbox.sh agent" in run:
                    found.append((path.name, job_id, item.get("id"), run, job, document))
    return found


def test_the_workflows_that_call_the_agent_are_found():
    names = {name for name, *_ in agent_calls()}
    assert {"implementer.yml", "rework.yml"} <= names


@pytest.mark.parametrize("call", agent_calls(), ids=lambda c: f"{c[0]}:{c[1]}:{c[2]}")
def test_m3_every_agent_call_has_telemetry_the_ledger_and_both_ceilings(call):
    _, _, _, run, _, _ = call
    for flag in (
        "--telemetry",
        '--ledger "$RUNNER_TEMP/run/ledger.jsonl"',
        '--ceiling "$MAX_RUN_TOKENS"',
        '--task-ceiling "$MAX_TASK_TOKENS"',
    ):
        assert flag in run, flag


@pytest.mark.parametrize("call", agent_calls(), ids=lambda c: f"{c[0]}:{c[1]}:{c[2]}")
def test_m3_every_job_that_calls_the_agent_hands_over_the_kill_switch_and_the_ceilings(call):
    name, job_id, _, _, job, document = call
    env = {**(document.get("env") or {}), **(job.get("env") or {})}
    for variable in ("FACTORY_KILL_SWITCH", "MAX_RUN_TOKENS", "MAX_TASK_TOKENS"):
        assert variable in env, (name, job_id, variable)
    assert "vars.FACTORY_KILL_SWITCH" in str(env["FACTORY_KILL_SWITCH"])


def test_m3_the_ceilings_are_described_as_per_run_on_actions_not_per_ticket():
    text = (DIR / "implementer.yml").read_text()
    for line in text.splitlines():
        if "ceiling" in line.lower() or "token" in line.lower():
            assert "per ticket" not in line.lower(), line
    assert "one run only" in text and "all rounds of this workflow run" in text


def test_l8_the_wip_job_is_a_reviewed_entry_so_removing_the_controls_is_a_finding(tmp_path):
    allowlist = ROOT / "factory" / "permissions-allowlist.json"
    entries = json.loads(allowlist.read_text())["jobs"]
    assert any(e["workflow"] == "implementer.yml" and e["job"] == "wip" for e in entries)
    # a pull request that makes `stopped` a constant changes the job: the check must say so
    copy = tmp_path / "workflows"
    copy.mkdir()
    for path in DIR.glob("*.yml"):
        (copy / path.name).write_text(path.read_text())
    text = (copy / "implementer.yml").read_text()
    assert "steps.controls.outputs.stopped" in text
    (copy / "implementer.yml").write_text(text.replace("steps.controls.outputs.stopped", "'false'"))
    done = subprocess.run(
        [
            sys.executable,
            str(ROOT / "factory/permissions_check.py"),
            "--workflows",
            str(copy),
            "--allowlist",
            str(allowlist),
        ],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert done.returncode == 1
    assert "implementer.yml / wip: changed since a person reviewed it" in done.stdout


# --- the breaker's window (security review L3) -------------------------------------------------


class FakeApi:
    """The two GitHub calls fetch_runs makes, over a list of (build conclusion) newest first."""

    def __init__(self, conclusions):
        self.runs = [{"id": 500 + i, "head_sha": "s" * 40} for i in range(len(conclusions))]
        self.builds = {500 + i: c for i, c in enumerate(conclusions)}
        self.calls = []

    def __call__(self, args):
        path = args[0]
        self.calls.append(path)
        if "/actions/workflows/implementer.yml/runs" in path:
            query = dict(p.split("=") for p in path.split("?", 1)[1].split("&"))
            per, page = int(query["per_page"]), int(query.get("page", 1))
            return {"workflow_runs": self.runs[(page - 1) * per : page * per]}
        run_id = int(path.split("/runs/")[1].split("/")[0])
        conclusion = self.builds[run_id]
        return {"jobs": [] if conclusion is None else [{"name": "build", "conclusion": conclusion}]}


def gate_over(api, monkeypatch, breaker=3):
    monkeypatch.setattr(stop_controls, "_gh_json", api)
    found, results = stop_controls.fetch_runs("o/r", "s" * 40, "1", need=breaker)
    return stop_controls.gate(runs=found, build_results=results, breaker=breaker)


def test_l3_ten_runs_that_built_nothing_do_not_push_three_failures_out_of_the_window(monkeypatch):
    api = FakeApi(["failure"] + ["skipped"] * 12 + ["failure", "failure"])
    verdict = gate_over(api, monkeypatch)
    assert verdict["stopped"] and verdict["control"] == "circuit_breaker"


def test_l3_a_cancelled_or_timed_out_build_is_a_failure_not_a_reset(monkeypatch):
    for conclusion in ("cancelled", "timed_out"):
        api = FakeApi([conclusion, "failure", "failure", "success"])
        assert gate_over(api, monkeypatch)["stopped"] is True, conclusion


def test_l3_a_success_still_closes_the_breaker_and_the_walk_stops_early(monkeypatch):
    api = FakeApi(["failure", "success"] + ["failure"] * 40)
    assert gate_over(api, monkeypatch)["stopped"] is False
    assert len([c for c in api.calls if c.endswith("/jobs")]) <= 3  # it did not read the history


def test_l3_the_walk_is_bounded_and_an_unknown_history_is_not_a_clear_one(monkeypatch):
    api = FakeApi(["skipped"] * 400)
    monkeypatch.setattr(stop_controls, "_gh_json", api)
    found, results = stop_controls.fetch_runs("o/r", "s" * 40, "1", need=3)
    assert len(api.calls) < 150  # a page cap, not the whole history
    assert gate_over(FakeApi(["skipped"] * 5), monkeypatch)["stopped"] is False


def test_l1_the_workflow_does_not_claim_the_switch_reaches_a_build_that_is_running():
    text = (DIR / "implementer.yml").read_text()
    assert "checked again before every agent step" not in text
    assert "gh run cancel" in text  # how a running build is stopped
