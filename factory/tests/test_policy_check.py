"""policy_check.py: the policy checks, run by trusted code on a pull request's files."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
pytestmark = pytest.mark.skipif(
    not (WORKFLOWS / "scan.yml").exists(), reason="the workflows are not installed"
)


def git(repo, *args):
    cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args]
    done = subprocess.run(cmd, cwd=repo, capture_output=True, text=True, check=True)
    return done.stdout.strip()


@pytest.fixture
def pull_request(tmp_path):
    """A copy of this repository, as the checkout of a pull request that changes nothing yet."""
    repo = tmp_path / "candidate"
    for name in (".github", "factory", "sandbox"):
        skip = shutil.ignore_patterns("__pycache__", "tests", "runs")
        shutil.copytree(ROOT / name, repo / name, ignore=skip)
    for name in ("uv.lock", "pyproject.toml"):
        shutil.copy(ROOT / name, repo / name)
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    return repo, git(repo, "rev-parse", "HEAD")


def check(pull_request):
    repo, base = pull_request
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "change", "--allow-empty")
    script = ROOT / "factory" / "policy_check.py"
    return subprocess.run(
        [sys.executable, "-I", str(script), "--candidate", str(repo), "--base", base],
        capture_output=True, text=True, cwd=repo.parent,
    )  # fmt: skip


def test_a_pull_request_that_changes_nothing_passes(pull_request):
    done = check(pull_request)
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_pull_request_that_empties_its_own_checks_still_fails(pull_request):
    workflows = pull_request[0] / ".github/workflows"
    always = "on: pull_request\npermissions: {}\njobs:\n  policy:\n    runs-on: x\n"
    (workflows / "scan.yml").write_text(always + "    steps:\n      - run: exit 0\n")
    script = pull_request[0] / "factory/permissions_check.py"
    script.write_text("print('HARMLESS-MARKER')\n")  # its own copy is never run
    done = check(pull_request)
    assert done.returncode == 1 and "HARMLESS-MARKER" not in done.stdout
    assert "scan.yml / policy: changed since" in done.stdout
    assert "scan.yml / scan: a reviewed job is missing" in done.stdout
    bad = always + "    steps:\n      - uses: actions/checkout@v4\n"
    (workflows / "new.yml").write_text(bad)
    done = check(pull_request)
    assert done.returncode == 1
    assert "actions/checkout@v4" in done.stdout and "persist-credentials" in done.stdout


def test_a_changed_reviewed_job_a_tagged_image_and_a_lock_change_each_fail(pull_request):
    repo, _ = pull_request

    def fails(path, old, new):
        target = repo / path
        before = target.read_text()
        assert old in before
        target.write_text(before.replace(old, new, 1))
        code = check(pull_request).returncode
        target.write_text(before)
        return code == 1

    assert fails(".github/workflows/implementer.yml", "contents: write", "contents: write-all")
    assert fails("sandbox/candidate.Dockerfile", "FROM python@sha256:", "FROM python:3.12 AS x #")
    assert fails("uv.lock", "https://files.pythonhosted.org/", "https://example.invalid/")


def test_a_link_in_place_of_a_checked_file_fails(pull_request):
    repo, _ = pull_request
    shutil.rmtree(repo / ".github/workflows")
    (repo / ".github/workflows").symlink_to(WORKFLOWS)  # points at files that would pass
    done = check(pull_request)
    assert done.returncode == 1 and "link" in done.stdout


def test_a_job_name_cannot_put_a_workflow_command_in_the_log(pull_request):
    (pull_request[0] / ".github/workflows/new.yml").write_text(
        "on: push\npermissions: {}\njobs:\n"
        '  "a\\n::error::made-up":\n    runs-on: x\n    steps: []\n'
    )
    done = check(pull_request)
    assert not any(line.lstrip().startswith("::") for line in done.stdout.splitlines())
