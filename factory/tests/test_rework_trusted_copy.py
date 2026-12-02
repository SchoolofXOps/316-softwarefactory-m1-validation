"""The rework round's evaluate and publish jobs judge, bind and describe with scripts from the base.

The reworked patch is the agent's work, and the scenarios run it. Both jobs keep two checkouts: the
default branch's `trusted/`, which holds every script they run, and the folder the patch lands in
(`candidate/` for evaluate, `work/` for publish), where nothing is run. Scripts run with
`python3 -I` from the workspace, and are told which repository to read.

The learner's repository has no YAML library, so the workflow is read as text.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "rework.yml"
TEXT = WORKFLOW.read_text() if WORKFLOW.exists() else ""

pytestmark = pytest.mark.skipif(not WORKFLOW.exists(), reason="rework.yml is not installed")

# job, the folder the patch is applied in
JOBS = [("evaluate", "candidate"), ("publish", "work")]


def job_block(name):
    match = re.search(rf"^  {re.escape(name)}:\n(.*?)(?=^  [a-z]+:\n|\Z)", TEXT, flags=re.M | re.S)
    assert match, f"no job called {name}"
    return match.group(1)


def code_of(text):
    """What the runner reads: the lines that are not comments."""
    return "\n".join(ln for ln in text.splitlines() if not ln.strip().startswith("#"))


def steps_of(job):
    parts = re.split(r"^      - ", job_block(job), flags=re.M)
    return ["      - " + p for p in parts[1:]]


def step_named(job, start):
    found = [s for s in steps_of(job) if re.match(rf"\s+- name: {re.escape(start)}", s)]
    assert found, f"no step called {start}"
    return found[0]


def script_of(step):
    """The `run:` script of a step: a block, or the one line after `run:`."""
    lines = step.splitlines()
    for i, line in enumerate(lines):
        match = re.match(r"\s+run: (.*)", line)
        if not match:
            continue
        if match.group(1).strip() != "|":
            return match.group(1)
        body = []
        for later in lines[i + 1 :]:
            if later.strip() and not later.startswith(" " * 10):
                break
            body.append(later[10:])
        return "\n".join(body)
    raise AssertionError("the step has no run:")


@pytest.mark.parametrize("job,folder", JOBS)
def test_the_job_has_a_trusted_checkout_and_a_checkout_for_the_patch(job, folder):
    checkouts = re.findall(
        r"uses: actions/checkout@\S+.*\n\s+with:\n((?:\s{10}.*\n)+)", job_block(job)
    )
    paths = [re.search(r"path: (\S+)", c).group(1) for c in checkouts]
    assert "trusted" in paths and folder in paths, paths
    for c in checkouts:
        assert "persist-credentials: false" in c


@pytest.mark.parametrize("job,folder", JOBS)
def test_every_script_the_job_runs_comes_from_the_trusted_copy(job, folder):
    code = code_of(job_block(job))
    assert "uv run" not in code
    scripts = re.findall(r"\S*(?:factory|scripts|sandbox)/[\w./-]+\.(?:py|sh)", code)
    assert scripts, f"{job} runs no factory script"
    for word in scripts:
        assert word.strip("\"'").startswith("trusted/"), f"{job}: {word} is not from trusted/"
    for line in code.splitlines():
        for match in re.finditer(r"python3?\s+(\S+)", line):
            # The scenario runner belongs to the evaluator repository and starts the candidate.
            if match.group(1).startswith("evaluator/"):
                continue
            assert match.group(1) == "-I", f"{job}: python without -I: {line.strip()}"


@pytest.mark.parametrize("job,folder", JOBS)
def test_only_the_dependency_install_works_inside_the_candidate(job, folder):
    for step in steps_of(job):
        if "working-directory" in code_of(step):
            assert "Install the candidate's dependencies" in step, step
            assert script_of(step).strip() == "uv sync --frozen"


@pytest.mark.parametrize("job,folder", JOBS)
def test_the_scripts_are_told_which_repository_to_read(job, folder):
    code = code_of(job_block(job))
    assert not re.search(r"(^|[;&|\s])cd\s", code)
    for line in code.splitlines():
        if "changed_paths.py" in line or re.search(r"bind\.py (apply|verify-published)", line):
            assert f"--repo {folder}" in line, line
        if re.search(r"\bgit (?!-C)(switch|apply|commit|push|config|rev-parse)", line):
            raise AssertionError(f"git runs in the workspace, not in {folder}/: {line.strip()}")


def test_the_decision_is_made_by_the_trusted_script():
    assert "python3 -I trusted/factory/bind.py decide" in step_named("evaluate", "Decide")


# --- what the steps do with a patch that edits the factory's own scripts ---------------------


@pytest.fixture
def workspace(tmp_path):
    """The job's folder: the base as trusted/, candidate/ and work/, artifacts beside them."""
    work = tmp_path / "ws"
    (work / ".factory-run").mkdir(parents=True)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    cand = work / "candidate"
    (cand / "docs").mkdir(parents=True)
    (cand / "docs" / "api.md").write_text("# API\n")
    (cand / "app").mkdir()
    (cand / "app" / "main.py").write_text("x = 1\n")
    skip = shutil.ignore_patterns("__pycache__", "tests")
    shutil.copytree(ROOT / "factory", cand / "factory", ignore=skip)
    for cmd in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-qm", "base"]):
        subprocess.run([*git, *cmd], cwd=cand, check=True, capture_output=True)
    shutil.copytree(cand / "factory", work / "trusted" / "factory")
    subprocess.run(["git", "clone", "-q", str(cand), str(work / "work")], check=True)
    return work, cand


def make_patch(cand, path, edit):
    target = cand / path
    target.write_text(edit(target.read_text()))
    patch = subprocess.run(["git", "diff"], cwd=cand, capture_output=True, check=True).stdout
    subprocess.run(["git", "checkout", "-q", "--", path], cwd=cand, check=True)
    return patch


def run_step(job, start, work, **extra):
    script = script_of(step_named(job, start))
    assert "${{" not in script
    # Built here, not passed through a fixture: a failing test prints its arguments, and the whole
    # environment of the machine does not belong in that output.
    env = {**os.environ, "GITHUB_WORKSPACE": str(work), "BRANCH": "factory/issue-1", **extra}
    return subprocess.run(
        ["bash", "-e", "-c", script], cwd=work, env=env, capture_output=True, text=True
    )


STEPS = [
    ("evaluate", "Apply the patch and bind the result to it", "change.patch"),
    ("publish", "Apply the rework patch and check the paths again", "delta.patch"),
]
MARKER = "print('HARMLESS-MARKER')\n"


@pytest.mark.parametrize("job,start,name", STEPS)
@pytest.mark.parametrize("path", ["factory/bind.py", "factory/changed_paths.py"])
def test_a_patch_to_a_factory_script_is_refused_and_the_patched_script_never_runs(
    workspace, job, start, name, path
):
    work, cand = workspace
    (work / ".factory-run" / name).write_bytes(make_patch(cand, path, lambda old: MARKER + old))
    done = run_step(job, start, work)
    assert done.returncode != 0, done.stdout + done.stderr
    assert "HARMLESS-MARKER" not in done.stdout + done.stderr


@pytest.mark.parametrize("job,start,name", STEPS)
def test_an_allowed_patch_goes_through_the_same_steps(workspace, job, start, name):
    work, cand = workspace
    (work / ".factory-run" / name).write_bytes(
        make_patch(cand, "docs/api.md", lambda old: old + "- GET /health\n")
    )
    done = run_step(job, start, work)
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_published_commit_is_checked_against_the_binding_from_the_trusted_copy(workspace):
    work, cand = workspace
    patch = make_patch(cand, "docs/api.md", lambda old: old + "- GET /health\n")
    (work / ".factory-run" / "change.patch").write_bytes(patch)
    (work / ".factory-run" / "delta.patch").write_bytes(patch)
    assert run_step("evaluate", STEPS[0][1], work).returncode == 0
    assert run_step("publish", STEPS[1][1], work).returncode == 0
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "commit", "-qm", "Rework"], cwd=work / "work", check=True)
    start = "Check this commit is the change that was evaluated"
    assert run_step("publish", start, work).returncode == 0
    (work / "work" / "docs" / "api.md").write_text("# something else\n")
    subprocess.run([*git, "commit", "-qam", "Another"], cwd=work / "work", check=True)
    assert run_step("publish", start, work).returncode != 0
