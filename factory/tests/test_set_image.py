"""set_image.py writes one image name and one digest into the GitOps folder, and nothing else.

It runs in the deliver workflow, in a job that can push. So it refuses anything it does not
expect: a tag instead of a digest, a name outside ghcr.io, a file whose shape has changed.
"""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "factory" / "set_image.py"
GOOD = "sha256:" + "ab" * 32
OTHER = "sha256:" + "cd" * 32

KUSTOMIZATION = f"""apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
namespace: courseflow
resources:
  - rollout.yaml
  - service.yaml
  - analysis-template.yaml
images:
  # Written by the deliver workflow (factory/set_image.py). Change it by a pull request only.
  - name: courseflow
    newName: ghcr.io/owner/repo
    digest: {GOOD}
"""


def run(path, *args):
    """Run the script. Unless a test names a repository, it is the one the --name belongs to."""
    args = list(args)
    if "--repository" not in args and "--name" in args:
        name = args[args.index("--name") + 1]
        args += ["--repository", name.removeprefix("ghcr.io/")]
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--file", str(path), *args],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
    )


@pytest.fixture
def kfile(tmp_path):
    path = tmp_path / "kustomization.yaml"
    path.write_text(KUSTOMIZATION)
    return path


def test_writes_the_new_name_and_digest_and_changes_no_other_line(kfile):
    result = run(kfile, "--name", "ghcr.io/someone/courseflow-factory", "--digest", OTHER)
    assert result.returncode == 0, result.stderr
    old, new = KUSTOMIZATION.splitlines(), kfile.read_text().splitlines()
    changed = [(a, b) for a, b in zip(old, new, strict=True) if a != b]
    assert changed == [
        ("    newName: ghcr.io/owner/repo", "    newName: ghcr.io/someone/courseflow-factory"),
        (f"    digest: {GOOD}", f"    digest: {OTHER}"),
    ]
    assert "courseflow-factory@" + OTHER in result.stdout


def test_the_same_digest_again_changes_nothing(kfile):
    result = run(kfile, "--name", "ghcr.io/owner/repo", "--digest", GOOD)
    assert result.returncode == 0
    assert kfile.read_text() == KUSTOMIZATION
    assert "unchanged" in result.stdout


@pytest.mark.parametrize(
    "digest",
    [
        "latest",
        "sha256:" + "ab" * 31,
        "sha256:" + "AB" * 32,
        "sha512:" + "ab" * 64,
        GOOD + "\n    newTag: latest",
        "",
    ],
)
def test_anything_but_a_sha256_digest_is_refused(kfile, digest):
    result = run(kfile, "--name", "ghcr.io/owner/repo", "--digest", digest)
    assert result.returncode == 2
    assert kfile.read_text() == KUSTOMIZATION


@pytest.mark.parametrize(
    "name",
    [
        "docker.io/owner/repo",
        "ghcr.io/Owner/repo",
        "ghcr.io/owner/repo:tag",
        "ghcr.io/owner",
        "ghcr.io/owner/repo\n  - name: x",
        "ghcr.io/../repo",
    ],
)
def test_a_name_outside_lower_case_ghcr_is_refused(kfile, name):
    result = run(kfile, "--name", name, "--digest", OTHER)
    assert result.returncode == 2
    assert kfile.read_text() == KUSTOMIZATION


@pytest.mark.parametrize(
    "edit",
    [
        lambda t: t.replace("    digest:", "    newTag: v1\n    digest:"),
        lambda t: (
            t + "  - name: sidecar\n    newName: ghcr.io/owner/other\n    digest: " + GOOD + "\n"
        ),
        lambda t: t.replace("  - name: courseflow", "  - name: something-else"),
        lambda t: t.replace(f"    digest: {GOOD}\n", ""),
        lambda t: t.replace("images:\n", "images:\n  - name: courseflow\n    newName: x\n"),
    ],
    ids=["a-tag-as-well", "a-second-image", "other-image-name", "no-digest-line", "twice"],
)
def test_a_file_whose_shape_has_changed_is_refused(tmp_path, edit):
    path = tmp_path / "kustomization.yaml"
    text = edit(KUSTOMIZATION)
    path.write_text(text)
    result = run(path, "--name", "ghcr.io/owner/repo", "--digest", OTHER)
    assert result.returncode == 2, result.stdout
    assert path.read_text() == text


def test_the_gitops_folder_in_this_repository_has_the_expected_shape():
    path = ROOT / "deploy" / "courseflow" / "kustomization.yaml"
    result = run(path, "--name", "ghcr.io/owner/repo", "--digest", GOOD, "--check")
    assert result.returncode == 0, result.stderr


# --- Minor 5: only the repository's own image name is accepted ---


def test_a_name_that_is_not_this_repositorys_own_is_refused(kfile):
    result = run(
        kfile, "--name", "ghcr.io/attacker/payload", "--digest", OTHER, "--repository", "owner/repo"
    )
    assert result.returncode == 2
    assert "owner/repo" in result.stderr
    assert kfile.read_text() == KUSTOMIZATION


def test_the_repository_name_is_compared_in_lower_case(kfile):
    result = run(
        kfile, "--name", "ghcr.io/owner/repo", "--digest", OTHER, "--repository", "Owner/Repo"
    )
    assert result.returncode == 0, result.stderr
    assert f"digest: {OTHER}" in kfile.read_text()


def test_the_repository_is_required(kfile):
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            str(SCRIPT),
            "--file",
            str(kfile),
            "--name",
            "ghcr.io/owner/repo",
            "--digest",
            OTHER,
        ],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
    )
    assert result.returncode == 2
    assert kfile.read_text() == KUSTOMIZATION


@pytest.mark.parametrize(
    "repository", ["owner", "owner/repo/extra", "owner/re po", "", "../repo", "owner/repo\n"]
)
def test_a_repository_that_is_not_owner_slash_repo_is_refused(kfile, repository):
    result = run(
        kfile, "--name", "ghcr.io/owner/repo", "--digest", OTHER, "--repository", repository
    )
    assert result.returncode == 2
    assert kfile.read_text() == KUSTOMIZATION
