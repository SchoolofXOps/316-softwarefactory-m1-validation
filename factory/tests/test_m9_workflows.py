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
    assert t.count('"$RUNNER_TEMP/trusted/sandbox/sandbox.sh" agent --token-env') == 3


def test_the_trusted_copy_is_made_outside_the_workspace_before_the_first_agent_step():
    """This replaces a test that required the sandbox script to be run from the workspace, which
    is where the agent's patch lands. That test asserted the hole."""
    for workflow, gates in (("implementer.yml", 3), ("rework.yml", 1)):
        build = load(workflow)["jobs"]["build"]["steps"]
        names = [s.get("name", "") for s in build]
        copy = next(i for i, n in enumerate(names) if n.startswith("Copy the trusted code"))
        agents = [i for i, s in enumerate(build) if 'sandbox.sh" agent' in s.get("run", "")]
        assert agents and copy < agents[0]
        run = build[copy]["run"]
        assert "archive HEAD factory sandbox" in run and '-C "$RUNNER_TEMP/trusted"' in run
        assert 'chmod -R a-w "$RUNNER_TEMP/trusted"' in run
        gate_steps = [s for s in build if s.get("id", "").startswith("gates")]
        assert len(gate_steps) == gates
        for step in gate_steps:
            run = step["run"]
            assert '--sandbox "$RUNNER_TEMP/trusted/sandbox/sandbox.sh"' in run
            assert '--scan-config "$RUNNER_TEMP/trusted/factory/scanners"' in run
            assert "--repo candidate --tree" in run  # a clean export of the judged tree
            assert "CLAUDE_CODE_OAUTH_TOKEN" not in yaml.safe_dump(step)


# Every job that has the agent's patch, or a pull request's files, next to the factory's scripts.
WITH_A_CANDIDATE = [
    ("implementer.yml", "build"), ("implementer.yml", "evaluate"), ("implementer.yml", "publish"),
    ("reviewer.yml", "prepare"), ("reviewer.yml", "gates"), ("reviewer.yml", "policy"),
    ("reviewer.yml", "scenarios"),
    ("rework.yml", "build"), ("rework.yml", "evaluate"), ("rework.yml", "publish"),
]  # fmt: skip


@pytest.mark.parametrize("workflow,job", WITH_A_CANDIDATE)
def test_nothing_that_judges_builds_or_publishes_is_taken_from_the_candidate(workflow, job):
    steps = load(workflow)["jobs"][job]["steps"]
    assert any((s.get("with") or {}).get("path") == "candidate" for s in steps)
    for step in steps:
        run = step.get("run", "")
        assert step.get("working-directory", "trusted") == "trusted", step
        assert "uv run" not in run, run
        for match in re.finditer(r"(\S*?)(?:factory|sandbox)/[\w./-]+", run):
            word = match.group(0).strip("\"'")
            assert "trusted/" in word, f"{job}: {word} is not from the trusted copy"
        for match in re.finditer(r"python3?(?=\s)\s+(\S+)", run):
            assert match.group(1) == "-I", f"{job}: python without -I: {run}"
        for line in run.splitlines():
            if "docker build" in line:
                assert "trusted" in line.split()[-1].strip('"'), line
            if re.search(r"(^|\s)(\.|source)\s+\S+\.env", line):
                assert ". trusted/sandbox/images.env" in line


def step_named(workflow, job, start):
    steps = load(workflow)["jobs"][job]["steps"]
    return next(s for s in steps if s.get("name", "").startswith(start))


@pytest.fixture
def candidate(tmp_path):
    """A workspace like the job's: the base's checkout, and the trusted copy outside it."""
    work, temp = tmp_path / "workspace", tmp_path / "temp"
    repo = work / "candidate"
    repo.mkdir(parents=True)
    temp.mkdir()
    for name in ("factory", "sandbox"):
        skip = shutil.ignore_patterns("__pycache__", "tests", "runs")
        shutil.copytree(ROOT / name, repo / name, ignore=skip)
    for name in ("pyproject.toml", "uv.lock", ".gitignore"):
        shutil.copy(ROOT / name, repo / name)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for cmd in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "base"]):
        subprocess.run([*git, *cmd], cwd=repo, check=True)
    out = tmp_path / "github-output"
    env = {**os.environ, "RUNNER_TEMP": str(temp), "GITHUB_OUTPUT": str(out)}
    yield work, temp, env
    subprocess.run(["chmod", "-R", "u+w", str(temp)])


def run_step(workflow, job, start, work, env):
    script = step_named(workflow, job, start)["run"]
    assert "${{" not in script
    # What GitHub runs when a step names no shell.
    return subprocess.run(["bash", "-e", "-c", script], cwd=work, env=env, capture_output=True,
                          text=True)  # fmt: skip


def marker_patch(repo, path="factory/run_state.py"):
    """A patch that puts a harmless marker at the top of one of the factory's own scripts."""
    old = (repo / path).read_text()
    (repo / path).write_text("print('HARMLESS-MARKER')\n" + old)
    patch = subprocess.run(["git", "diff"], cwd=repo, capture_output=True, check=True).stdout
    (repo / path).write_text(old)
    assert b"HARMLESS-MARKER" in patch
    return patch


@pytest.mark.parametrize("path", ["factory/run_state.py", "factory/changed_paths.py"])
def test_the_build_steps_refuse_a_patch_to_the_factory_and_never_run_it(candidate, path):
    work, temp, env = candidate
    done = run_step("implementer.yml", "build", "Copy the trusted code", work, env)
    assert done.returncode == 0, done.stderr
    out = temp / "run/agent-0"
    out.mkdir(parents=True)
    (out / "agent.patch").write_bytes(marker_patch(work / "candidate", path))
    (out / "execution.json").write_text('[{"type": "result", "subtype": "success"}]')
    check = run_step("implementer.yml", "build", "Check the agent's result, attempt 0", work, env)
    paths = run_step("implementer.yml", "build", "Check the changed paths, attempt 0", work, env)
    assert check.returncode == 0 and paths.returncode == 1, check.stderr + paths.stderr
    assert "HARMLESS-MARKER" not in check.stdout + paths.stdout
    assert "HARMLESS-MARKER" not in (work / "candidate" / path).read_text()
    env = {**env, "AGENT1": "skipped", "AGENT2": "skipped"}
    named = run_step("implementer.yml", "build", "Name the outcome", work, env)
    assert named.returncode == 0 and "HARMLESS-MARKER" not in named.stdout
    assert "outcome=path_violation" in Path(env["GITHUB_OUTPUT"]).read_text()


def test_evaluate_and_publish_refuse_the_same_patch_before_they_apply_it(candidate):
    work, temp, env = candidate
    skip = shutil.ignore_patterns(".git")
    shutil.copytree(work / "candidate", work / "trusted", ignore=skip)
    (work / ".factory-run").mkdir()
    (work / ".factory-run/change.patch").write_bytes(marker_patch(work / "candidate"))
    env = {**env, "TREE": "0" * 40, "BRANCH": "factory/issue-1"}
    for job, start in (("evaluate", "Apply the patch"), ("publish", "Check the patch")):
        done = run_step("implementer.yml", job, start, work, env)
        assert done.returncode != 0 and "HARMLESS-MARKER" not in done.stdout + done.stderr
        text = (work / "candidate/factory/run_state.py").read_text()
        assert "HARMLESS-MARKER" not in text


def test_the_round_is_named_by_the_steps_that_ran_and_not_by_the_files_that_exist(candidate):
    work, temp, env = candidate
    run_step("implementer.yml", "build", "Copy the trusted code", work, env)
    (temp / "run/check-9.json").write_text('{"is_error": false}')
    for one, two, expected in (("skipped", "skipped", "0"), ("success", "skipped", "1"),
                               ("failure", "success", "2")):  # fmt: skip
        Path(env["GITHUB_OUTPUT"]).write_text("")
        steps = {**env, "AGENT1": one, "AGENT2": two}
        run_step("implementer.yml", "build", "Name the outcome", work, steps)
        text = Path(env["GITHUB_OUTPUT"]).read_text()
        assert f"rounds_used={expected}\n" in text and "outcome=incomplete" in text


# What each job uploads. A new upload has to be added here by someone who has thought about it.
UPLOADS = {
    ("implementer.yml", "build"): ["${{ runner.temp }}/outbox"],
    ("implementer.yml", "evaluate"): ["holdout-public/holdout.json", "holdout-public/binding.json"],
    ("reviewer.yml", "prepare"): [".factory-run/review-input"],
    ("reviewer.yml", "gates"): ["${{ runner.temp }}/outbox"],
    ("reviewer.yml", "scenarios"): [
        "scenarios-public/holdout.json", "scenarios-public/binding.json",
    ],
    ("reviewer.yml", "review"): ["${{ runner.temp }}/outbox"],
    ("reviewer.yml", "post"): ["${{ runner.temp }}/outbox/verdict.json"],
    ("rework.yml", "prepare"): [
        ".factory-run/in/findings.json", ".factory-run/in/verdict.json",
        ".factory-run/in/ticket.md", ".factory-run/in/next.json",
    ],
    ("rework.yml", "build"): ["${{ runner.temp }}/outbox"],
    ("rework.yml", "evaluate"): ["holdout-public/holdout.json", "holdout-public/binding.json"],
}  # fmt: skip


def test_text_leaves_a_job_only_through_the_outbox_and_no_transcript_does():
    found = {}
    for workflow in ("implementer.yml", "reviewer.yml", "rework.yml"):
        for job, body in load(workflow)["jobs"].items():
            for step in body.get("steps", []):
                if "upload-artifact" in step.get("uses", ""):
                    found.setdefault((workflow, job), []).extend(
                        step["with"]["path"].strip().splitlines()
                    )
    assert found == UPLOADS
    for job in ("review", "post", "gates"):
        steps = load("reviewer.yml")["jobs"][job]["steps"]
        assert any("outbox.py" in s.get("run", "") for s in steps)
    for workflow in ("implementer.yml", "rework.yml"):
        build = load(workflow)["jobs"]["build"]["steps"]
        assert any("outbox.py" in s.get("run", "") for s in build)
    assert load("implementer.yml")["jobs"]["build"]["outputs"]["text"] == (
        "${{ steps.outbox.outputs.text }}"
    )
    publish = yaml.safe_dump(load("implementer.yml")["jobs"]["publish"])
    assert "push-error" not in publish and "pr-error" not in publish


@pytest.mark.parametrize(
    "workflow,job",
    [("implementer.yml", "evaluate"), ("reviewer.yml", "scenarios"), ("rework.yml", "evaluate")],
)
def test_the_holdout_always_uses_a_container_and_no_variable_can_turn_it_off(workflow, job):
    run = step_named(workflow, job, "Run the scenarios")
    assert "--isolation container" in run["run"] and "ISOLATION" not in yaml.safe_dump(run)
    assert '--twin-image "$PYTHON_BASE_IMAGE"' in run["run"]
    assert "FACTORY_HOLDOUT_ISOLATION" not in text(workflow)
    apply = step_named(workflow, job, "Apply the")
    assert "--expect-tree" in apply["run"]
    if workflow != "reviewer.yml":  # a person's pull request may touch any path
        assert apply["run"].index("changed_paths.py") < apply["run"].index("bind.py apply")


def test_a_dependency_change_stops_before_any_image_is_built_and_goes_to_a_person():
    jobs = load("reviewer.yml")["jobs"]
    wanted = "${{ steps.classify.outputs.deps_changed }}"
    assert jobs["prepare"]["outputs"]["deps_changed"] == wanted
    for job in ("gates", "scenarios"):
        assert "needs.prepare.outputs.deps_changed == 'false'" in jobs[job]["if"]
    for name, body in jobs.items():
        if any("docker build" in s.get("run", "") for s in body["steps"]):
            assert name in ("gates", "scenarios")
    run = step_named("reviewer.yml", "decide", "What happens next")
    assert "DEPS_CHANGED" in run["env"] and "needs_human" in run["run"]


def test_the_tier_comes_from_git_and_the_policy_checks_run_from_the_default_branch():
    jobs = load("reviewer.yml")["jobs"]
    for name in ("tier", "behavior_changed", "deps_changed"):
        wanted = "${{ steps.classify.outputs." + name + " }}"
        assert jobs["prepare"]["outputs"][name] == wanted
    policy = jobs["policy"]
    refs = [s["with"] for s in policy["steps"] if "checkout" in s.get("uses", "")]
    assert "ref" not in refs[0] and refs[0]["path"] == "trusted"
    assert refs[1]["ref"] == "${{ needs.prepare.outputs.head_sha }}"
    run = next(s for s in policy["steps"] if "policy_check.py" in s.get("run", ""))["run"]
    assert "trusted/.venv/bin/python -I trusted/factory/policy_check.py" in run
    assert policy["permissions"] == {"contents": "read"}
    post = step_named("reviewer.yml", "post", "Post the verdict")
    assert '[ "$POLICY_JOB" = "success" ] && [ "$POLICY_RESULT" = "pass" ]' in post["run"]
    assert "policy" in jobs["post"]["needs"]
    assert "rework_guard.py next" in text("reviewer.yml") and "--static" in text("reviewer.yml")


def test_rework_runs_its_agent_in_the_sandbox_once_with_a_prompt_from_a_file():
    body = text("rework.yml")
    assert "claude-code-action" not in body
    assert body.count('"$RUNNER_TEMP/trusted/sandbox/sandbox.sh" agent --token-env') == 1
    assert "prompts/agent-rework.md" in body
    assert secret_steps("rework.yml", "build", "CLAUDE_CODE_OAUTH_TOKEN") == ["agent"]


def test_each_task_has_its_own_state_and_it_is_removed_at_the_end():
    for workflow, task in (("implementer.yml", '--task "$ISSUE"'),
                           ("rework.yml", '--task "rework-$PR"')):  # fmt: skip
        build = load(workflow)["jobs"]["build"]["steps"]
        agents = [s for s in build if 'sandbox.sh" agent' in s.get("run", "")]
        assert all(task in s["run"] for s in agents)
        last = next(s for s in build if 'sandbox.sh" down' in s.get("run", ""))
        assert last["if"] == "always()"


def test_the_publishing_token_is_given_only_to_the_steps_that_use_it():
    for workflow in ("implementer.yml", "rework.yml"):
        publish = load(workflow)["jobs"]["publish"]
        assert "GH_TOKEN" not in publish.get("env", {})
        for step in publish["steps"]:
            if "GH_TOKEN" in step.get("env", {}):
                assert re.search(r"git -C candidate push|gh pr ", step["run"]), step["name"]
                assert "git apply" not in step["run"]


def test_a_failing_policy_check_fails_the_step_in_scan_yml(tmp_path):
    step = step_named("scan.yml", "policy", "Policy checks")
    assert "|" not in step["run"].replace("||", "")  # a pipe would hide the exit code
    python = tmp_path / "base/.venv/bin/python"
    python.parent.mkdir(parents=True)
    for code in (0, 1):
        python.write_text(f"#!/bin/sh\nexit {code}\n")
        python.chmod(0o755)
        env = {**os.environ, "BASE_SHA": "x"}
        assert run_step("scan.yml", "policy", "Policy checks", tmp_path, env).returncode == code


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
    assert "--isolation container" in steps[run]["run"]
    assert "candidate-runtime" in steps[run]["run"]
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
    assert "--sandbox trusted/sandbox/sandbox.sh" in run["run"]
    assert "--scan-config trusted/factory/scanners" in run["run"]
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


def test_the_policy_job_runs_the_base_scripts_on_the_pull_requests_files():
    run = step_named("scan.yml", "policy", "Policy checks")["run"]
    assert "base/.venv/bin/python -I base/factory/policy_check.py" in run
    assert "--candidate head" in run


def test_the_shipped_workflows_pass_the_permissions_check_and_say_what_is_still_open():
    allow = permissions_check.load_allowlist_text(
        (ROOT / "factory" / "permissions-allowlist.json").read_text()
    )
    result = permissions_check.analyse_folder(DIR, allow)
    assert result["ok"], result["findings"]
    assert {(o["workflow"], o["job"]) for o in result["open"]} == {("reviewer.yml", "review")}


def test_the_agent_prompts_are_files_from_the_base_and_name_no_ticket_expression():
    for name in ("attempt", "repair-1", "repair-2", "rework"):
        body = (ROOT / "factory" / "prompts" / f"agent-{name}.md").read_text()
        assert "${{" not in body
        workflow = text("rework.yml" if name == "rework" else "implementer.yml")
        wanted = f'--prompt-file "$RUNNER_TEMP/trusted/factory/prompts/agent-{name}.md"'
        assert workflow.count(wanted) == 1
