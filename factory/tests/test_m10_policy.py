"""Module 10: the delivery folder and the cluster scripts are policy, and the app image is pinned.

An agent's change that touches `deploy/` would change what runs in the cluster without a build,
and `cluster/` holds the scripts that guard which cluster is used. Both are a person's change.
"""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FACTORY = ROOT / "factory"
sys.path.insert(0, str(FACTORY))
import protected_paths  # noqa: E402
import risk  # noqa: E402
import supply_chain_check  # noqa: E402


@pytest.mark.parametrize(
    "path",
    [
        "deploy/courseflow/kustomization.yaml",
        "deploy/courseflow/rollout.yaml",
        "deploy/argocd/application.yaml",
        "Deploy/courseflow/rollout.yaml",
        "cluster/create.sh",
        "cluster/versions.env",
        "cluster/watcher-rbac.yaml",
    ],
)
def test_the_delivery_folder_and_the_cluster_scripts_are_protected_and_tier_high(path):
    assert protected_paths.is_protected(path)
    assert risk.classify_path(path) == "high"


def test_an_app_file_named_deploy_is_not_caught_by_the_new_rule():
    assert not protected_paths.is_protected("app/deploy.py")
    assert not protected_paths.is_protected("docs/deploy/notes.md")


def test_the_app_dockerfile_is_checked_for_pinned_images(tmp_path):
    (tmp_path / "factory").mkdir()
    (tmp_path / "factory" / "agent.Dockerfile").write_text("FROM scratch\n")
    (tmp_path / "Dockerfile").write_text("FROM python:3.12-slim\n")
    cmd = [sys.executable, str(FACTORY / "supply_chain_check.py"), "images", "--root"]
    done = subprocess.run([*cmd, str(tmp_path)], capture_output=True, text=True)
    assert done.returncode == 1
    assert "UNPINNED Dockerfile: python:3.12-slim" in done.stdout


def test_the_app_dockerfile_in_this_repository_is_pinned():
    result = supply_chain_check.check_dockerfile("Dockerfile", (ROOT / "Dockerfile").read_text())
    assert result["ok"], result["findings"]
