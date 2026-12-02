"""Protected policy paths: one list, read by the blast-radius check and by the risk tier.

The blast-radius check (changed_paths.py) stops an unattended run. The risk tier (risk.py) tells
the merge policy how careful a person must be. Both must agree on what is policy, so both read
protected_paths.py, and these tests check that they do.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

FACTORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FACTORY))

import changed_paths  # noqa: E402
import protected_paths  # noqa: E402
import risk  # noqa: E402

EXISTING = {"docs/api.md", "app/bookings.py", "tests/test_bookings.py", "factory/risk.py"}

PROTECTED_SAMPLES = [
    ".github/workflows/implementer.yml",
    ".github/CODEOWNERS",
    ".github/dependabot.yml",
    "factory/risk.py",
    "factory/hooks/guard.sh",
    "factory/scanners/semgrep-rules.yml",
    "sandbox/run-sandboxed.sh",
    "sandbox/proxy/squid.conf",
    ".claude/settings.json",
    ".claude/hooks/x.sh",
    ".claude/skills/a/SKILL.md",
    "CODEOWNERS",
    "docs/CODEOWNERS",  # GitHub reads CODEOWNERS from docs/ too
    "REVIEW.md",
    "docs/REVIEW.md",
    "AGENTS.md",
    "CLAUDE.md",
    ".gitleaks.toml",
    ".gitleaksignore",
    ".semgrepignore",
    ".semgrep.yml",
    ".gitmodules",
    ".gitattributes",
    "docs/.gitattributes",
    ".mcp.json",
    "pyproject.toml",
    "uv.lock",
    ".GitHub/workflows/x.yml",  # case-insensitive file systems
    "FACTORY/risk.py",
    "docs/Codeowners",
]

NOT_PROTECTED = [
    "app/bookings.py",
    "app/templates/index.html",
    "docs/api.md",
    "docs/architecture.md",
    "tests/test_new.py",
    "migrations/0002_note.sql",
    "docs/factory-notes.md",
]


@pytest.mark.parametrize("path", PROTECTED_SAMPLES)
def test_protected(path):
    assert protected_paths.is_protected(path) is True


@pytest.mark.parametrize("path", NOT_PROTECTED)
def test_not_protected(path):
    assert protected_paths.is_protected(path) is False


@pytest.mark.parametrize("path", PROTECTED_SAMPLES)
def test_risk_agrees_protected_is_high(path):
    assert risk.classify_path(path) == "high"


@pytest.mark.parametrize("path", PROTECTED_SAMPLES)
@pytest.mark.parametrize("status", ["A", "M", "D"])
def test_blast_radius_agrees_protected_is_a_violation(path, status):
    result = changed_paths.evaluate([(status, path)], existing=EXISTING)
    assert result["ok"] is False
    assert any(v["path"] == path for v in result["violations"])


def test_protected_reason_says_so():
    result = changed_paths.evaluate([("M", "docs/CODEOWNERS")], existing=EXISTING)
    assert "policy" in result["violations"][0]["reason"].lower()


def test_rename_out_of_a_protected_folder_is_a_violation_on_the_old_path():
    result = changed_paths.evaluate([("R", "docs/risk.py", "factory/risk.py")], existing=EXISTING)
    assert any(v["path"] == "factory/risk.py" for v in result["violations"])


def test_rename_into_a_protected_folder_is_a_violation_on_the_new_path():
    result = changed_paths.evaluate([("R", ".github/x.md", "docs/api.md")], existing=EXISTING)
    assert any(v["path"] == ".github/x.md" for v in result["violations"])


# ---- modes, symlinks, submodules: they need a real repository --------------------------------
def git(repo, *args):
    done = subprocess.run(
        ["git", "-c", "protocol.file.allow=always", *args], cwd=repo, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "user.email", "t@example.invalid")
    git(r, "config", "user.name", "t")
    for rel, body in {
        "app/a.py": "x = 1\n",
        "docs/api.md": "# api\n",
        "tests/test_a.py": "def test():\n    pass\n",
        "factory/tool.py": "print(1)\n",
        ".github/workflows/w.yml": "on: push\n",
    }.items():
        p = r / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    git(r, "add", "-A")
    git(r, "commit", "-qm", "base")
    return r


def run_check(repo):
    done = subprocess.run(
        [sys.executable, str(FACTORY / "changed_paths.py"), "--repo", str(repo)],
        capture_output=True,
        text=True,
    )
    import json

    return done.returncode, json.loads(done.stdout)


def reasons(result):
    return " | ".join(f"{v['path']}: {v['reason']}" for v in result["violations"])


def test_clean_tree_is_ok(repo):
    (repo / "docs/api.md").write_text("# api\nmore\n")
    rc, result = run_check(repo)
    assert rc == 0, result


def test_new_symlink_in_an_allowed_folder_is_refused(repo):
    os.symlink("../.github/workflows/w.yml", repo / "docs/link.md")
    rc, result = run_check(repo)
    assert rc == 1 and "symlink" in reasons(result).lower()


def test_staged_symlink_is_refused(repo):
    os.symlink("../factory/tool.py", repo / "app/tool.py")
    git(repo, "add", "-A")
    rc, result = run_check(repo)
    assert rc == 1 and "symlink" in reasons(result).lower()


def test_existing_file_turned_into_symlink_is_refused(repo):
    (repo / "docs/api.md").unlink()
    os.symlink("../factory/tool.py", repo / "docs/api.md")
    rc, result = run_check(repo)
    assert rc == 1 and "symlink" in reasons(result).lower()


def test_mode_change_is_refused(repo):
    os.chmod(repo / "app/a.py", 0o755)
    rc, result = run_check(repo)
    assert rc == 1 and "mode" in reasons(result).lower()


def test_new_executable_file_is_refused(repo):
    f = repo / "app/run.sh"
    f.write_text("#!/bin/sh\n")
    os.chmod(f, 0o755)
    rc, result = run_check(repo)
    assert rc == 1 and "mode" in reasons(result).lower()


def test_staged_mode_change_is_refused(repo):
    os.chmod(repo / "app/a.py", 0o755)
    git(repo, "add", "-A")
    rc, result = run_check(repo)
    assert rc == 1


def test_nested_repository_is_refused(repo):
    sub = repo / "docs/vendor"
    sub.mkdir()
    git(sub, "init", "-q")
    (sub / "f.txt").write_text("x")
    git(sub, "add", "-A")
    git(sub, "-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "s")
    rc, result = run_check(repo)
    assert rc == 1 and (
        "submodule" in reasons(result).lower() or "nested" in reasons(result).lower()
    )


def test_gitlink_added_to_the_index_is_refused(repo, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q", "-b", "main")
    (other / "f").write_text("x")
    git(other, "add", "-A")
    git(other, "-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "s")
    sha = git(other, "rev-parse", "HEAD").strip()
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{sha},docs/vendor")
    rc, result = run_check(repo)
    assert rc == 1 and (
        "submodule" in reasons(result).lower() or "gitlink" in reasons(result).lower()
    )


def test_rename_of_a_policy_file_is_refused_on_both_ends(repo):
    git(repo, "mv", "factory/tool.py", "docs/tool.py")
    rc, result = run_check(repo)
    assert rc == 1
    assert {"factory/tool.py"} <= {v["path"] for v in result["violations"]}


def test_delete_of_a_workflow_is_refused(repo):
    (repo / ".github/workflows/w.yml").unlink()
    rc, result = run_check(repo)
    assert rc == 1 and ".github/workflows/w.yml" in reasons(result)


def test_codeowners_in_docs_is_refused(repo):
    (repo / "docs/CODEOWNERS").write_text("* @someone\n")
    rc, result = run_check(repo)
    assert rc == 1 and "policy" in reasons(result).lower()
