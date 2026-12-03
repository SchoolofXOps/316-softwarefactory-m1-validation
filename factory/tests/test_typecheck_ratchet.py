"""Module 12: the stricter check and its ratchet.

factory/typecheck.py and factory/strict-exceptions.txt.

The stricter setting is mypy --strict on every file under app/. Files on the exception list are
skipped until the ratchet fixes them, one per run. The list can only shrink: a change that adds a
name fails `shrink-only`, and `check` exempts only names that are on EVERY list it is given (the
base's and the candidate's), so adding a name exempts nothing even before a person looks.
"""

import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "factory"))
import protected_paths  # noqa: E402
import run_gates  # noqa: E402
import typecheck  # noqa: E402

GOOD = "def add(a: int, b: int) -> int:\n    return a + b\n"
BAD = "def add(a, b):\n    return a + b\n"


def make_repo(tmp_path, files, exceptions=()):
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    (tmp_path / "factory").mkdir(exist_ok=True)
    listing = tmp_path / "factory" / "strict-exceptions.txt"
    listing.write_text("# comment\n\n" + "".join(f"{e}\n" for e in exceptions))
    return listing


def check(tmp_path, *lists):
    return typecheck.check(tmp_path, [Path(p) for p in lists])


# --- the list -------------------------------------------------------------------------------------


def test_the_list_ignores_comments_and_blank_lines(tmp_path):
    listing = make_repo(tmp_path, {}, ["app/a.py", "app/b.py"])
    assert typecheck.read_list(listing) == ["app/a.py", "app/b.py"]


def test_shrink_only_refuses_an_added_name_and_allows_a_removed_or_moved_one(tmp_path):
    base = tmp_path / "base.txt"
    base.write_text("app/a.py\napp/b.py\n")
    head = tmp_path / "head.txt"
    head.write_text("app/b.py\n")
    assert typecheck.shrink_only(base, head) == {"ok": True, "added": [], "removed": ["app/a.py"]}
    head.write_text("app/b.py\napp/a.py\n")
    assert typecheck.shrink_only(base, head)["ok"] is True
    head.write_text("app/a.py\napp/b.py\napp/c.py\n")
    assert typecheck.shrink_only(base, head) == {"ok": False, "added": ["app/c.py"], "removed": []}
    # the same name spelled differently is the same name
    head.write_text("./app/a.py\nAPP/b.py\n")
    assert typecheck.shrink_only(base, head)["ok"] is True


def test_shrink_only_on_the_command_line_exits_1_when_the_list_grows(tmp_path):
    base = tmp_path / "base.txt"
    base.write_text("app/a.py\n")
    head = tmp_path / "head.txt"
    head.write_text("app/a.py\napp/new.py\n")
    done = subprocess.run(
        [sys.executable, "-I", str(ROOT / "factory/typecheck.py"), "shrink-only",
         "--base", str(base), "--head", str(head)],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert done.returncode == 1
    assert json.loads(done.stdout)["added"] == ["app/new.py"]


def test_next_skips_files_only_a_person_may_change():
    entries = ["app/logs.py", "app/metrics.py", "app/main.py", "app/db.py"]
    assert typecheck.next_file(entries) == "app/main.py"
    assert typecheck.next_file(["app/logs.py"]) is None
    assert typecheck.next_file([]) is None


def test_remove_takes_one_name_off_and_keeps_the_rest(tmp_path):
    listing = make_repo(tmp_path, {}, ["app/a.py", "app/b.py"])
    typecheck.remove(listing, "app/a.py")
    assert typecheck.read_list(listing) == ["app/b.py"]
    assert listing.read_text().startswith("# comment")
    with pytest.raises(ValueError):
        typecheck.remove(listing, "app/a.py")


# --- the check ------------------------------------------------------------------------------------


def test_a_strictly_typed_file_passes_and_an_untyped_one_fails(tmp_path):
    listing = make_repo(tmp_path, {"app/__init__.py": "", "app/good.py": GOOD, "app/bad.py": BAD})
    result = check(tmp_path, listing)
    assert result["ok"] is False
    assert result["strict_files"] == ["app/__init__.py", "app/bad.py", "app/good.py"]
    assert any("app/bad.py" in line for line in result["mypy_output"])


def test_a_file_on_the_list_is_skipped(tmp_path):
    listing = make_repo(
        tmp_path, {"app/__init__.py": "", "app/good.py": GOOD, "app/bad.py": BAD}, ["app/bad.py"]
    )
    result = check(tmp_path, listing)
    assert result["ok"] is True, result
    assert result["exempt"] == ["app/bad.py"]


def test_a_name_on_only_one_of_two_lists_exempts_nothing(tmp_path):
    head = make_repo(tmp_path, {"app/__init__.py": "", "app/bad.py": BAD}, ["app/bad.py"])
    base = tmp_path / "base-list.txt"
    base.write_text("")  # the base never had it: the candidate added it
    result = check(tmp_path, head, base)
    assert result["ok"] is False and result["exempt"] == []


def test_ignore_comments_do_not_count_as_a_fix(tmp_path):
    sneaky = "def add(a, b):  # type: ignore\n    return a + b\n"
    listing = make_repo(tmp_path, {"app/__init__.py": "", "app/s.py": sneaky})
    result = check(tmp_path, listing)
    assert result["ok"] is False
    assert {"path": "app/s.py", "line": 1, "why": typecheck.IGNORE_WHY} in result["findings"]
    inline = "# mypy: ignore-errors\n" + BAD
    listing = make_repo(tmp_path, {"app/s.py": inline})
    assert check(tmp_path, listing)["ok"] is False


def test_a_config_file_in_the_checked_folder_is_not_read(tmp_path):
    listing = make_repo(tmp_path, {"app/__init__.py": "", "app/bad.py": BAD})
    (tmp_path / "mypy.ini").write_text("[mypy]\nignore_errors = True\n")
    (tmp_path / "setup.cfg").write_text("[mypy]\nignore_errors = True\n")
    assert check(tmp_path, listing)["ok"] is False


def test_a_stale_name_is_reported(tmp_path):
    listing = make_repo(tmp_path, {"app/__init__.py": ""}, ["app/gone.py"])
    result = check(tmp_path, listing)
    assert result["ok"] is False
    assert result["findings"][0]["path"] == "app/gone.py"


# --- this repository ------------------------------------------------------------------------------


def test_this_repository_passes_its_own_check():
    result = typecheck.check(ROOT, [ROOT / "factory" / "strict-exceptions.txt"])
    assert result["ok"] is True, result
    assert result["exempt"], "the ratchet has work to do while the list is not empty"
    for name in typecheck.read_list(ROOT / "factory" / "strict-exceptions.txt"):
        assert (ROOT / name).is_file(), name


def test_the_checker_is_pinned_to_one_version():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    pins = [d for d in project["dependency-groups"]["dev"] if d.startswith("mypy")]
    assert len(pins) == 1 and "==" in pins[0]


def test_the_list_and_the_checkers_config_files_are_policy_files():
    for path in ("factory/strict-exceptions.txt", "mypy.ini", ".mypy.ini", "app/mypy.ini"):
        assert protected_paths.is_protected(path), path


def test_strict_types_is_a_standing_gate_and_runs_from_the_trusted_copy():
    gates = run_gates.default_gates(acceptance=None)
    names = [g["name"] for g in gates]
    assert names[:3] == ["ruff", "architecture lint", "tests"]
    assert names[3] == "strict types"
    assert gates[3]["cmd"] == ["uv", "run", "python", "factory/typecheck.py", "check"]
    assert run_gates.sandboxed(gates[3]["cmd"]) == [
        "python", "-I", "/trusted/factory/typecheck.py", "check",
    ]  # fmt: skip
