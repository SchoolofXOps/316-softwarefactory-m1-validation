"""What Module 10's deliver workflow may and may not do, as tests a reviewer would do by eye.

deliver.yml builds the image of a commit on the default branch, pushes it to ghcr.io and opens a
pull request that changes one line pair in the GitOps folder. It is the only workflow that can
write a package, it holds no agent credential, and it never runs code from a pull request.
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
DELIVER = DIR / "deliver.yml"
AGENT_CREDENTIALS = ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "EVALUATOR_TOKEN")


def load(path=DELIVER):
    return yaml.safe_load(path.read_text())


def triggers(workflow):
    return workflow.get("on", workflow.get(True))


def steps(job):
    return load()["jobs"][job]["steps"]


def run_text(job):
    return "\n".join(str(s.get("run", "")) for s in steps(job))


def test_deliver_exists_and_starts_with_no_permissions():
    assert DELIVER.exists()
    assert load()["permissions"] == {}


def test_it_runs_for_the_default_branch_only_never_for_a_pull_request():
    on = triggers(load())
    assert set(on) == {"push", "workflow_dispatch"}
    assert on["push"]["branches"] == ["main"]
    # A change to the GitOps folder alone builds nothing, so the workflow's own pull request
    # cannot start it again.
    assert not any(p.startswith("deploy") for p in on["push"]["paths"])
    assert {"app/**", "Dockerfile", "pyproject.toml", "uv.lock"} <= set(on["push"]["paths"])


def test_two_jobs_with_the_least_they_need():
    jobs = load()["jobs"]
    assert set(jobs) == {"image", "manifest"}
    assert jobs["image"]["permissions"] == {"contents": "read", "packages": "write"}
    assert jobs["manifest"]["permissions"] == {"contents": "write", "pull-requests": "write"}
    assert jobs["manifest"]["needs"] == "image"


def test_runs_one_at_a_time_and_never_cancels_a_half_done_release():
    concurrency = load()["concurrency"]
    assert concurrency["group"] == "deliver"
    assert concurrency["cancel-in-progress"] is False


def test_no_agent_credential_and_no_secret_but_the_jobs_own_token():
    text = DELIVER.read_text()
    for name in AGENT_CREDENTIALS:
        assert name not in text
    used = set(re.findall(r"secrets\.([A-Za-z_][A-Za-z0-9_]*)", text))
    assert used <= {"GITHUB_TOKEN"}
    assert "sandbox.sh" not in text and "claude" not in text.lower().replace("claude.md", "")


def test_no_job_anywhere_holds_an_agent_credential_and_can_write_code_or_packages():
    for path in sorted(DIR.glob("*.yml")):
        workflow = load(path)
        for name, job in workflow["jobs"].items():
            perms = job.get("permissions", workflow.get("permissions"))
            writes = {k for k, v in (perms or {}).items() if v == "write"}
            holds = [c for c in AGENT_CREDENTIALS[:2] if c in yaml.safe_dump(job)]
            assert not (holds and writes & {"contents", "packages"}), (path.name, name)


def test_deliver_is_the_only_workflow_that_can_write_a_package():
    for path in sorted(DIR.glob("*.yml")):
        workflow = load(path)
        for name, job in workflow["jobs"].items():
            perms = job.get("permissions", workflow.get("permissions")) or {}
            if perms.get("packages") == "write":
                assert (path.name, name) == ("deliver.yml", "image")


def test_both_checkouts_drop_their_credentials():
    for job in ("image", "manifest"):
        checkouts = [s for s in steps(job) if str(s.get("uses", "")).startswith("actions/checkout")]
        assert len(checkouts) == 1
        assert checkouts[0]["with"]["persist-credentials"] is False


def test_the_image_is_built_for_both_platforms_pushed_by_digest_and_linked_to_the_repository():
    build = next(s for s in steps("image") if "build-push-action" in str(s.get("uses", "")))
    given = build["with"]
    assert set(given["platforms"].split(",")) == {"linux/amd64", "linux/arm64"}
    assert given["push"] is True
    assert given["provenance"] is False
    assert "org.opencontainers.image.source=" in given["labels"]
    outputs = load()["jobs"]["image"]["outputs"]
    assert "steps.build.outputs.digest" in outputs["digest"]


def test_the_image_job_checks_both_platforms_are_in_the_pushed_index():
    text = run_text("image")
    assert "imagetools inspect" in text
    assert "linux/amd64" in text and "linux/arm64" in text


def test_the_image_job_runs_no_repository_script():
    text = run_text("image")
    for word in ("python", "uv ", "pytest", "bash ", "./", "make "):
        assert word not in text, word


def test_the_manifest_job_changes_one_file_with_the_trusted_script_and_opens_a_pull_request():
    text = run_text("manifest")
    assert "python3 -I factory/set_image.py" in text
    assert "deploy/courseflow/kustomization.yaml" in text
    assert "git diff --name-only" in text
    assert "gh pr create" in text
    assert "--force" not in text and " -f " not in text
    assert "refs/heads/deliver/" in text
    assert "gh pr merge" not in text


def test_only_the_expected_file_may_change_in_the_manifest_job(tmp_path):
    """Run the workflow's own check step against a tree with a second changed file."""
    step = next(s for s in steps("manifest") if s.get("id") == "onlyfile")
    repo = tmp_path / "repo"
    (repo / "deploy" / "courseflow").mkdir(parents=True)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path)}

    def git(*args):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)

    git("init", "-q")
    git("config", "user.email", "t@example.invalid")
    git("config", "user.name", "t")
    (repo / "deploy" / "courseflow" / "kustomization.yaml").write_text("a\n")
    (repo / "README.md").write_text("a\n")
    git("add", ".")
    git("commit", "-qm", "base")
    (repo / "deploy" / "courseflow" / "kustomization.yaml").write_text("b\n")
    ok = subprocess.run(["bash", "-c", step["run"]], cwd=repo, env=env, capture_output=True)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    (repo / "README.md").write_text("b\n")
    bad = subprocess.run(["bash", "-c", step["run"]], cwd=repo, env=env, capture_output=True)
    assert bad.returncode != 0


def test_every_action_is_pinned_and_every_job_reviewed():
    result = supply_chain_check.check_pins("deliver.yml", DELIVER.read_text())
    assert result["ok"], result["findings"]
    allowlist = permissions_check.load_allowlist_text(
        (ROOT / "factory" / "permissions-allowlist.json").read_text()
    )
    analysed = permissions_check.analyse_folder(DIR, allowlist)
    assert analysed["ok"], analysed["findings"]
    deliver = {j["job"]: j for j in analysed["jobs"] if j["workflow"] == "deliver.yml"}
    assert not deliver["image"]["untrusted_code"]
    assert not deliver["manifest"]["untrusted_code"]
    assert deliver["image"]["write_permissions"] == ["packages"]


def test_actionlint_is_clean():
    if not shutil.which("actionlint"):
        pytest.skip("actionlint is not installed")
    done = subprocess.run(["actionlint", str(DELIVER)], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
