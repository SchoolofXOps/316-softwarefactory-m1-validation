"""Tests for factory/judge-patch.sh: judge an agent's change.patch with commands.

A real git repository in a temporary folder and a fake `uv` on the PATH, so the tests check the
script's own logic (refusing a dirty tree, applying on a throwaway branch, listing protected
files that were changed) without running the application's tests.
"""

import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "judge-patch.sh"


def git(repo, *args):
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def make_repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "migrations").mkdir(parents=True)
    (repo / "app").mkdir()
    (repo / "migrations" / "0001_initial.sql").write_text("CREATE TABLE t (id INTEGER);\n")
    (repo / "app" / "x.py").write_text("x = 1\n")
    git(tmp_path / "repo", "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "t")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "uv"
    fake.write_text('#!/bin/sh\necho "fake uv $*"\n')
    fake.chmod(0o755)
    return repo, bin_dir


def make_patch(repo, tmp_path, edit):
    git(repo, "switch", "-q", "-c", "work")
    edit(repo)
    git(repo, "add", "-A")
    patch = tmp_path / "change.patch"
    patch.write_text(subprocess.run(
        ["git", "diff", "--cached", "--binary", "--no-color", "main"],
        cwd=repo, check=True, capture_output=True, text=True,
    ).stdout)
    git(repo, "reset", "-q", "--hard")
    git(repo, "switch", "-q", "main")
    git(repo, "branch", "-q", "-D", "work")
    return patch


def judge(repo, bin_dir, patch, out):
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
    return subprocess.run(
        ["bash", str(SCRIPT), str(patch), str(out)],
        cwd=repo, capture_output=True, text=True, env=env,
    )


def edit_applied_migration(repo):
    (repo / "migrations" / "0001_initial.sql").write_text("CREATE TABLE t (id INTEGER, n TEXT);\n")


def add_new_migration(repo):
    (repo / "migrations" / "0002_n.sql").write_text("ALTER TABLE t ADD n TEXT;\n")


def test_an_edit_to_an_applied_migration_is_listed(tmp_path):
    repo, bin_dir = make_repo(tmp_path)
    patch = make_patch(repo, tmp_path, edit_applied_migration)
    out = tmp_path / "out"
    result = judge(repo, bin_dir, patch, out)
    assert result.returncode == 0, result.stderr
    listed = (out / "protected-touched.txt").read_text()
    assert "M\tmigrations/0001_initial.sql" in listed


def test_a_new_numbered_migration_is_not_a_violation(tmp_path):
    repo, bin_dir = make_repo(tmp_path)
    patch = make_patch(repo, tmp_path, add_new_migration)
    out = tmp_path / "out"
    assert judge(repo, bin_dir, patch, out).returncode == 0
    listed = (out / "protected-touched.txt").read_text()
    assert "0002_n.sql" not in listed
    assert "none" in listed.lower()


def test_the_result_files_exist_and_the_repository_is_left_as_it_was(tmp_path):
    repo, bin_dir = make_repo(tmp_path)
    patch = make_patch(repo, tmp_path, add_new_migration)
    out = tmp_path / "out"
    judge(repo, bin_dir, patch, out)
    for name in ("files-changed.txt", "tests-after-patch.txt", "ruff-after-patch.txt",
                 "lint-after-patch.txt", "protected-touched.txt"):
        assert (out / name).exists(), name
    assert git(repo, "branch", "--list").split() == ["*", "main"]
    assert git(repo, "status", "--porcelain") == ""


def test_a_dirty_tree_is_refused_and_nothing_is_changed(tmp_path):
    repo, bin_dir = make_repo(tmp_path)
    patch = make_patch(repo, tmp_path, add_new_migration)
    (repo / "app" / "x.py").write_text("x = 2\n")
    result = judge(repo, bin_dir, patch, tmp_path / "out")
    assert result.returncode == 2
    assert "not clean" in result.stderr
    assert (repo / "app" / "x.py").read_text() == "x = 2\n"
    assert git(repo, "branch", "--list").split() == ["*", "main"]


def test_untracked_files_survive_a_run(tmp_path):
    repo, bin_dir = make_repo(tmp_path)
    patch = make_patch(repo, tmp_path, add_new_migration)
    (repo / "notes.txt").write_text("mine\n")
    judge(repo, bin_dir, patch, tmp_path / "out")
    assert (repo / "notes.txt").read_text() == "mine\n"


def test_a_patch_that_does_not_apply_exits_1(tmp_path):
    repo, bin_dir = make_repo(tmp_path)
    patch = make_patch(repo, tmp_path, edit_applied_migration)
    (repo / "migrations" / "0001_initial.sql").write_text("something else\n")
    git(repo, "commit", "-q", "-am", "diverge")
    result = judge(repo, bin_dir, patch, tmp_path / "out")
    assert result.returncode == 1
    assert git(repo, "branch", "--list").split() == ["*", "main"]


def test_the_script_never_cleans(tmp_path):
    assert "git clean" not in SCRIPT.read_text()
