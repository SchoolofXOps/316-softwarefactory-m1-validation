"""The path check and the risk tier read the same machine-readable git output."""

import subprocess
import sys
from pathlib import Path

import pytest

FACTORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FACTORY))
import changed_paths  # noqa: E402
import diffparse  # noqa: E402
import risk  # noqa: E402
import scan_gate  # noqa: E402
from protected_paths import is_protected  # noqa: E402

ZERO = "000000"


def change(path, status="A", old=ZERO, new="100644"):
    return {"path": path, "status": status, "old_mode": old, "new_mode": new}


RESTRICTED = [
    change(".github/workflows/café.yml"),
    change("factory/über.py"),
    change("docs/link.md", new="120000"),
    change("docs/sub", new="160000"),
    change("docs/run.md", new="100755"),
    change("docs/a.md", status="M", old="100644", new="100755"),
    change("docs/a.md", status="T", old="100644", new="120000"),
    change("docs/a\nb.md"),
    change("docs/bad\udcff.md"),
    change("factory/x.py", status="D", old="100644", new=ZERO),  # the old end of a rename
]


@pytest.mark.parametrize("one", RESTRICTED, ids=lambda c: ascii(c["path"]) + c["status"])
def test_both_readers_restrict_the_same_change(one):
    assert changed_paths.judge([one], set())["ok"] is False
    assert risk.classify_changes([one])["tier"] == "high"


def test_git_itself_feeds_both_with_quoted_names_and_renames(tmp_path):
    def git(*args):
        done = subprocess.run(["git", *args], cwd=tmp_path, capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    git("init", "-q")
    git("config", "user.email", "t@example.invalid")
    git("config", "user.name", "t")
    (tmp_path / "factory").mkdir()
    (tmp_path / "factory/x.py").write_text("a = 1\n" * 20)
    git("add", "-A")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    (tmp_path / "docs").mkdir()
    (tmp_path / "app").mkdir()
    git("mv", "factory/x.py", "docs/x.md")
    (tmp_path / "app/café.py").write_text("x = 1\n")
    git("add", "-A")
    changes = changed_paths.tree_changes(tmp_path, base, git("write-tree"))
    paths = {c["path"] for c in changes}
    assert {"factory/x.py", "docs/x.md"} <= paths  # both ends, because renames are switched off
    result = risk.classify_changes(changes)
    assert result["tier"] == "high" and result["behavior_changed"] is True
    assert changed_paths.judge(changes, {"factory/x.py"})["ok"] is False


def test_raw_output_that_cannot_be_parsed_is_an_error_and_then_high():
    for raw in (b"garbage\0x\0", b":100644 100644 a b\0x\0", b":100644 100644 a b M\0"):
        with pytest.raises(ValueError):
            changed_paths.parse_raw_z(raw)
    result = risk.classify_changes(None)
    assert result["tier"] == "high" and result["behavior_changed"] is True


def test_a_diff_header_the_text_parser_does_not_know_is_kept_and_high():
    text = (
        "diff --git a/docs/a.md b/docs/a.md\n--- a/docs/a.md\n+++ b/docs/a.md\n"
        '@@ -1,1 +1,1 @@\n-a\n+b\ndiff --git "a/app/caf\\303\\251.py" "b/app/caf\\303\\251.py"\n'
    )
    result = risk.classify_files(diffparse.parse(text))
    assert result["tier"] == "high" and result["behavior_changed"] is True


@pytest.mark.parametrize(
    "path",
    [
        "tests/unit/conftest.py", "conftest.py", "app/ruff.toml", ".ruff.toml", "pytest.ini",
        "tests/.pytest.ini", "tox.ini", "setup.cfg", "uv.toml", "app/pyproject.toml",
    ],
)  # fmt: skip
def test_files_that_configure_the_checks_are_protected(path):
    assert is_protected(path)
    assert changed_paths.judge([change(path)], set())["ok"] is False
    assert risk.classify_path(path) == "high"


def test_every_scanner_config_name_is_also_a_protected_name():
    for name in scan_gate.CONFIG_NAMES | {"gitleaks.toml", "semgrep-rules.yml", "versions.json"}:
        assert name in scan_gate.CONFIG_NAMES
        assert is_protected(f"docs/{name}"), name
