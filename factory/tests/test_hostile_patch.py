"""A patch that comes back from the sandbox is hostile input.

It is judged by trusted code, as a tree in a throw-away index, before one byte of it touches the
checkout. Every marker here is a harmless string that this file makes up.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

FACTORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FACTORY))
import changed_paths  # noqa: E402

MARKER = "HARMLESS-MARKER"


def git(repo, *args, data=None):
    done = subprocess.run(["git", *args], cwd=repo, input=data, capture_output=True)
    assert done.returncode == 0, done.stderr.decode()
    return done.stdout


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "candidate"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "t@example.invalid")
    git(root, "config", "user.name", "t")
    for rel, body in {
        "app/main.py": "x = 1\n",
        "tests/test_old.py": "def test_old():\n    pass\n",
        "factory/run_state.py": "print('base')\n",
        "pyproject.toml": "[project]\n",
        ".gitignore": ".factory-run/\n.venv/\n*.pyc\n",
    }.items():
        (root / rel).parent.mkdir(exist_ok=True)
        (root / rel).write_text(body)
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    return root


def make_patch(repo, tmp_path, files, name="agent.patch", deletes=()):
    """What an agent container would send back: a diff made in its own copy."""
    copy = tmp_path / f"agent-{name}"
    subprocess.run(["cp", "-R", str(repo), str(copy)], check=True)
    git(copy, "add", "-A")
    base = git(copy, "write-tree").decode().strip()
    for rel, body in files.items():
        (copy / rel).parent.mkdir(parents=True, exist_ok=True)
        if isinstance(body, Path):
            (copy / rel).symlink_to(body)
        else:
            (copy / rel).write_text(body)
    for rel in deletes:
        (copy / rel).unlink()
    git(copy, "add", "-A", "-f")
    patch = tmp_path / name
    patch.write_bytes(git(copy, "diff", "--cached", "--binary", base))
    return patch


def check(repo, patch, *extra):
    done = subprocess.run(
        [sys.executable, "-I", str(FACTORY / "changed_paths.py"), "--repo", str(repo),
         "--patch", str(patch), *extra],
        capture_output=True, text=True, cwd=patch.parent,
    )  # fmt: skip
    return done, json.loads(done.stdout)


def untouched(repo):
    status = git(repo, "status", "--porcelain", "--ignored")
    return status == b"" and MARKER not in (repo / "factory/run_state.py").read_text()


@pytest.mark.parametrize(
    "path",
    [
        "factory/run_state.py",
        "sandbox/images.env",
        "sandbox/sandbox.sh",
        ".factory-run/gates-9.json",
        ".venv/bin/python",
        "app/__pycache__/main.cpython-312.pyc",
        "pyproject.toml",
        "uv.lock",
        "tests/unit/conftest.py",
        "app/ruff.toml",
        "docs/CODEOWNERS",
    ],
)
def test_a_patch_to_this_path_is_refused_and_the_checkout_is_not_changed(repo, tmp_path, path):
    patch = make_patch(repo, tmp_path, {path: f"print('{MARKER}')\n"})
    done, result = check(repo, patch, "--apply")
    assert done.returncode == 1 and result["ok"] is False
    assert path in [v["path"] for v in result["violations"]]
    assert untouched(repo)


def test_a_symlink_an_executable_file_and_an_edited_test_are_refused(repo, tmp_path):
    link = make_patch(repo, tmp_path, {"docs/link": Path("../factory")}, "link.patch")
    assert check(repo, link, "--apply")[0].returncode == 1
    edited = make_patch(repo, tmp_path, {"tests/test_old.py": "pass\n"}, "edited.patch")
    assert check(repo, edited, "--apply")[0].returncode == 1
    text = make_patch(repo, tmp_path, {"app/run": "echo hi\n"}, "mode.patch").read_text()
    mode = tmp_path / "mode2.patch"
    mode.write_text(text.replace("new file mode 100644", "new file mode 100755"))
    assert check(repo, mode, "--apply")[0].returncode == 1
    assert untouched(repo)


def test_a_patch_that_is_not_a_patch_is_refused(repo, tmp_path):
    bad = tmp_path / "bad.patch"
    bad.write_text("this is not a patch\n")
    done, result = check(repo, bad, "--apply")
    assert done.returncode == 1 and result["ok"] is False and untouched(repo)


def test_an_allowed_patch_is_applied_and_the_tree_is_named(repo, tmp_path):
    patch = make_patch(repo, tmp_path, {"app/main.py": "x = 2\n", "tests/test_new.py": "y = 1\n"})
    done, result = check(repo, patch)
    assert done.returncode == 0 and untouched(repo)  # without --apply nothing changes
    done, result = check(repo, patch, "--apply")
    assert done.returncode == 0 and result["changed"] == ["app/main.py", "tests/test_new.py"]
    assert git(repo, "write-tree").decode().strip() == result["tree"]
    assert (repo / "app/main.py").read_text() == "x = 2\n"


def test_a_repair_round_is_judged_on_the_whole_change_since_the_base(repo, tmp_path):
    first = make_patch(repo, tmp_path, {"tests/test_new.py": "y = 1\n"}, "one.patch")
    assert check(repo, first, "--apply")[0].returncode == 0
    second = make_patch(repo, tmp_path, {"tests/test_new.py": "y = 2\n"}, "two.patch")
    done, result = check(repo, second, "--apply")
    assert done.returncode == 0, result  # still a new file compared with the base
    assert (repo / "tests/test_new.py").read_text() == "y = 2\n"


def test_an_empty_patch_changes_nothing(repo, tmp_path):
    empty = tmp_path / "empty.patch"
    empty.write_bytes(b"")
    done, result = check(repo, empty, "--apply")
    assert done.returncode == 0 and result["changed"] == []


def test_the_export_holds_exactly_the_tree_even_when_attributes_ask_to_hide_files(repo, tmp_path):
    (repo / ".gitattributes").write_text("app/main.py export-ignore\n")
    git(repo, "add", "-A")
    tree = git(repo, "write-tree").decode().strip()
    (repo / ".venv").mkdir()
    (repo / ".venv/extra.py").write_text(MARKER)
    out = tmp_path / "export"
    changed_paths.export_tree(repo, tree, out)
    files = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
    listed = git(repo, "ls-tree", "-r", "--name-only", tree).decode().split()
    assert files == sorted(listed) and "app/main.py" in files
