"""The publish job judges and describes the change with scripts from the base, never from the patch.

The patch is the agent's work. If the job applied it and then ran `factory/changed_paths.py` from
the same folder, a patch that edits that script would be judged by itself. So the publish job has
two checkouts of the base commit: `trusted/` holds every script it runs, `candidate/` is where the
patch lands and where nothing is run. The scripts run with `python3 -I`, from the workspace, and
are told which repository to read.

The learner's repository has no YAML library, so the workflow is read as text.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "implementer.yml"
TEXT = WORKFLOW.read_text() if WORKFLOW.exists() else ""

pytestmark = pytest.mark.skipif(not WORKFLOW.exists(), reason="implementer.yml is not installed")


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


def test_publish_has_a_trusted_checkout_and_a_candidate_checkout_and_both_drop_credentials():
    checkouts = re.findall(
        r"uses: actions/checkout@\S+.*\n\s+with:\n((?:\s{10}.*\n)+)", job_block("publish")
    )
    paths = sorted(re.search(r"path: (\S+)", c).group(1) for c in checkouts)
    assert paths == ["candidate", "trusted"]
    for c in checkouts:
        assert "persist-credentials: false" in c


def test_every_script_publish_runs_comes_from_the_trusted_copy():
    code = code_of(job_block("publish"))
    assert "uv run" not in code
    assert "working-directory" not in code
    scripts = re.findall(r"\S*(?:factory|scripts|sandbox)/[\w./-]+\.(?:py|sh)", code)
    assert scripts, "publish runs no factory script"
    for word in scripts:
        assert word.strip("\"'").startswith("trusted/"), f"{word} is not from trusted/"
    for match in re.finditer(r"python3?\s+(\S+)", code):
        assert match.group(1) == "-I", f"python without -I: {match.group(0)}"


def test_publish_names_the_repository_it_judges_and_never_changes_into_it():
    code = code_of(job_block("publish"))
    assert not re.search(r"(^|[;&|\s])cd\s", code)
    for line in code.splitlines():
        if "changed_paths.py" in line:
            assert "--repo candidate" in line, line
        if re.search(r"\bgit (?!-C)(switch|apply|commit|push|config|rev-parse)", line):
            raise AssertionError(f"git runs in the workspace, not in candidate/: {line.strip()}")


# --- what the steps do with a patch that edits the factory's own scripts ---------------------


@pytest.fixture
def workspace(tmp_path):
    """The job's folder: the base twice (trusted/ and candidate/) and the artifact beside them."""
    work = tmp_path / "work"
    (work / ".factory-run").mkdir(parents=True)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    cand = work / "candidate"
    (cand / "docs").mkdir(parents=True)
    (cand / "docs" / "api.md").write_text("# API\n")
    (cand / "app").mkdir()
    (cand / "app" / "main.py").write_text("x = 1\n")
    (cand / ".gitignore").write_text(".factory-run/\n")
    skip = shutil.ignore_patterns("__pycache__", "tests")
    shutil.copytree(ROOT / "factory", cand / "factory", ignore=skip)
    for cmd in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-qm", "base"]):
        subprocess.run([*git, *cmd], cwd=cand, check=True, capture_output=True)
    shutil.copytree(cand / "factory", work / "trusted" / "factory")
    return work, cand


def make_patch(cand, path, edit):
    target = cand / path
    target.write_text(edit(target.read_text()))
    patch = subprocess.run(["git", "diff"], cwd=cand, capture_output=True, check=True).stdout
    subprocess.run(["git", "checkout", "-q", "--", path], cwd=cand, check=True)
    return patch


def run_step(work):
    script = script_of(step_named("publish", "Apply the patch"))
    assert "${{" not in script
    # The environment is built here, not passed through a fixture: a failing test prints its
    # arguments, and the whole environment of the machine does not belong in that output.
    env = {**os.environ, "GITHUB_WORKSPACE": str(work), "BRANCH": "factory/issue-1"}
    return subprocess.run(
        ["bash", "-e", "-c", script], cwd=work, env=env, capture_output=True, text=True
    )


@pytest.mark.parametrize("path", ["factory/changed_paths.py", "factory/evidence.py"])
def test_a_patch_to_a_factory_script_is_refused_and_the_patched_script_never_runs(workspace, path):
    work, cand = workspace
    marker = "print('HARMLESS-MARKER')\n"
    (work / ".factory-run" / "change.patch").write_bytes(
        make_patch(cand, path, lambda old: marker + old)
    )
    done = run_step(work)
    assert done.returncode != 0, done.stdout + done.stderr
    assert "HARMLESS-MARKER" not in done.stdout + done.stderr
    assert '"ok": false' in done.stdout or "factory/" in done.stdout


def test_an_allowed_patch_goes_through_the_same_step(workspace):
    work, cand = workspace
    (work / ".factory-run" / "change.patch").write_bytes(
        make_patch(cand, "docs/api.md", lambda old: old + "- GET /health\n")
    )
    done = run_step(work)
    assert done.returncode == 0, done.stdout + done.stderr
    assert '"ok": true' in done.stdout
