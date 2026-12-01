"""What Module 9 changes in the workflows, as tests a reviewer would otherwise do by eye.

The folder can be overridden (FACTORY_WORKFLOWS_DIR) so the same tests can be pointed at an
older set of workflows and shown to fail.
"""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "factory"))
import permissions_check  # noqa: E402
import supply_chain_check  # noqa: E402

DIR = Path(os.environ.get("FACTORY_WORKFLOWS_DIR", ROOT / ".github" / "workflows"))
pytestmark = pytest.mark.skipif(
    not (DIR / "implementer.yml").exists(), reason="workflows are not installed"
)


def text(name):
    return (DIR / name).read_text()


def load(name):
    return yaml.safe_load(text(name))


def step_text(job, step):
    return yaml.safe_dump(step)


def secret_steps(workflow, job, secret):
    found = []
    for step in load(workflow)["jobs"][job].get("steps", []):
        if secret in yaml.safe_dump(step):
            found.append(step.get("id") or step.get("name"))
    return found


def test_every_workflow_starts_with_no_permissions():
    for path in sorted(DIR.glob("*.yml")):
        assert yaml.safe_load(path.read_text()).get("permissions") == {}, path.name


def test_every_action_is_pinned_to_a_full_commit():
    for path in sorted(DIR.glob("*.yml")):
        result = supply_chain_check.check_pins(path.name, path.read_text())
        assert result["ok"], result["findings"]


def test_actionlint_is_clean():
    if not shutil.which("actionlint"):
        pytest.skip("actionlint is not installed")
    done = subprocess.run(
        ["actionlint", *map(str, sorted(DIR.glob("*.yml")))], capture_output=True, text=True
    )
    assert done.returncode == 0, done.stdout


def test_the_model_credential_is_named_only_in_the_three_agent_steps_of_the_build_job():
    assert secret_steps("implementer.yml", "build", "CLAUDE_CODE_OAUTH_TOKEN") == [
        "agent0",
        "agent1",
        "agent2",
    ]
    for job in load("implementer.yml")["jobs"]:
        if job != "build":
            assert "CLAUDE_CODE_OAUTH_TOKEN" not in yaml.safe_dump(
                load("implementer.yml")["jobs"][job]
            )


def test_the_agent_steps_use_the_sandbox_and_not_the_agent_action_on_the_runner():
    t = text("implementer.yml")
    assert "claude-code-action" not in t
    assert t.count("sandbox/sandbox.sh agent --token-env") == 3


def test_gates_run_in_the_sandbox_with_the_scanner_configuration_taken_from_the_base():
    build = load("implementer.yml")["jobs"]["build"]["steps"]
    names = [s.get("name", "") for s in build]
    keep = names.index("Keep the scanner configuration from the base")
    first_agent = names.index("Agent, attempt 0")
    assert keep < first_agent
    gate_steps = [s for s in build if s.get("id", "").startswith("gates")]
    assert len(gate_steps) == 3
    for s in gate_steps:
        run = s["run"]
        assert "--sandbox sandbox/sandbox.sh" in run
        assert '--scan-config "$RUNNER_TEMP/base/factory/scanners"' in run
        assert "CLAUDE_CODE_OAUTH_TOKEN" not in yaml.safe_dump(s)  # a gate step holds no credential


def test_the_build_job_has_a_read_only_token_and_no_docker_socket():
    build = load("implementer.yml")["jobs"]["build"]
    assert all(v == "read" for v in build["permissions"].values())
    assert "docker.sock" not in text("implementer.yml")


def test_the_holdout_job_runs_the_candidate_in_a_container_and_holds_the_token_in_one_step():
    steps = load("implementer.yml")["jobs"]["evaluate"]["steps"]
    names = [s.get("name", s.get("uses", "")) for s in steps]
    build_image = names.index("Build the candidate's runtime image")
    fetch = names.index("Fetch the evaluator repository")
    run = names.index("Run the scenarios against the candidate")
    assert build_image < fetch < run
    assert secret_steps("implementer.yml", "evaluate", "EVALUATOR_TOKEN") == [
        "Fetch the evaluator repository"
    ]
    assert "--isolation" in steps[run]["run"] and "candidate-runtime" in steps[run]["run"]
    assert "secrets." not in yaml.safe_dump(steps[run])


def test_the_reviewers_scenarios_job_does_the_same():
    steps = load("reviewer.yml")["jobs"]["scenarios"]["steps"]
    names = [s.get("name", s.get("uses", "")) for s in steps]
    assert names.index("Build the candidate's runtime image") < names.index(
        "Fetch the evaluator repository"
    )
    run = steps[names.index("Run the scenarios against the candidate")]["run"]
    assert "--isolation" in run and "candidate-runtime" in run
    assert secret_steps("reviewer.yml", "scenarios", "EVALUATOR_TOKEN") == [
        "Fetch the evaluator repository"
    ]


def test_the_reviewers_standing_gates_run_in_the_sandbox_and_scan_what_the_pull_request_changed():
    run = [s for s in load("reviewer.yml")["jobs"]["gates"]["steps"] if s.get("id") == "run"][0]
    assert "--sandbox ../trusted/sandbox/sandbox.sh" in run["run"]
    assert "--scan-config ../trusted/factory/scanners" in run["run"]
    assert "FACTORY_SCAN_BASE_REF" in run["env"]


def test_the_pull_request_scan_reads_its_scripts_and_configuration_from_the_base_and_holds_no_secret():  # noqa: E501
    wf = load("scan.yml")
    t = text("scan.yml")
    assert "pull_request_target" not in (wf.get(True) or wf.get("on"))
    assert "secrets." not in t.replace("secrets.GITHUB_TOKEN", "")
    on = wf.get(True) or wf.get("on")
    assert "pull_request" in on
    scan = wf["jobs"]["scan"]["steps"]
    assert scan[0]["with"]["path"] == "base" and "base.sha" in scan[0]["with"]["ref"]
    run = [s for s in scan if "scan_gate.py" in s.get("run", "")][0]["run"]
    assert "base/factory/scan_gate.py" in run and "--config-dir base/factory/scanners" in run
    for job in wf["jobs"].values():
        assert all(v == "read" for v in job["permissions"].values())


def test_the_policy_job_reads_the_allowlist_from_the_base_not_from_the_pull_request():
    run = [
        s
        for s in load("scan.yml")["jobs"]["policy"]["steps"]
        if "permissions_check" in s.get("run", "")
    ][0]["run"]
    assert "--allowlist factory/permissions-allowlist.json" in run  # relative to the base checkout
    assert "--workflows ../head/.github/workflows" in run


def test_the_shipped_workflows_pass_the_permissions_check_and_say_what_is_still_open():
    allow = permissions_check.load_allowlist_text(
        (ROOT / "factory" / "permissions-allowlist.json").read_text()
    )
    result = permissions_check.analyse_folder(DIR, allow)
    assert result["ok"], result["findings"]
    assert {(o["workflow"], o["job"]) for o in result["open"]} == {
        ("reviewer.yml", "review"),
        ("rework.yml", "build"),
        ("rework.yml", "evaluate"),
    }


def test_the_agent_prompts_are_files_from_the_base_and_name_no_ticket_expression():
    for name in ("agent-attempt.md", "agent-repair-1.md", "agent-repair-2.md"):
        body = (ROOT / "factory" / "prompts" / name).read_text()
        assert "${{" not in body
    assert re.search(
        r"sandbox\.sh agent .*--prompt-file factory/prompts/agent-attempt\.md",
        text("implementer.yml"),
        re.S,
    )
