"""Tests for factory/check_lessons.py: the format check for docs/lessons-learned.md.

The script checks the shape of the entries. It cannot check who wrote one or whether it is true;
that is what the pull request review is for.
"""

import subprocess
import sys
from pathlib import Path

FACTORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FACTORY))

import check_lessons  # noqa: E402

GOOD = """# Lessons learned

Some intro text that is not an entry.

## 2026-11-28 migration edited instead of added
- What happened: a run edited an applied migration.
- Enforced by: factory/hooks/protect-paths.py
- Commit: a1b2c3d

## 2026-11-29 tests built a private database
- What happened: a test made its own SQLite file.
- Enforced by: advisory
- Commit: pending
"""


def problems(text, root):
    return check_lessons.check(text, root)


def make_root(tmp_path):
    (tmp_path / "factory" / "hooks").mkdir(parents=True)
    (tmp_path / "factory" / "hooks" / "protect-paths.py").write_text("")
    return tmp_path


def test_a_good_file_has_no_problems(tmp_path):
    assert problems(GOOD, make_root(tmp_path)) == []


def test_a_file_with_no_entries_is_fine(tmp_path):
    assert problems("# Lessons learned\n\nNothing yet.\n", tmp_path) == []


def test_an_entry_must_say_what_enforces_it_or_say_advisory(tmp_path):
    text = GOOD.replace("- Enforced by: advisory\n", "")
    found = problems(text, make_root(tmp_path))
    assert any("Enforced by" in p.message for p in found)


def test_an_enforcing_check_that_does_not_exist_is_a_problem(tmp_path):
    text = GOOD.replace("factory/hooks/protect-paths.py", "factory/hooks/gone.py")
    found = problems(text, make_root(tmp_path))
    assert any("gone.py" in p.message and "does not exist" in p.message for p in found)


def test_the_date_must_be_a_real_date(tmp_path):
    found = problems(GOOD.replace("2026-11-28", "2026-13-45"), make_root(tmp_path))
    assert any("date" in p.message for p in found)


def test_the_heading_needs_a_title(tmp_path):
    text = GOOD.replace("2026-11-29 tests built a private database", "2026-11-29")
    found = problems(text, tmp_path)
    assert any("title" in p.message for p in found)


def test_commit_must_be_a_hash_or_pending(tmp_path):
    found = problems(GOOD.replace("a1b2c3d", "soon"), make_root(tmp_path))
    assert any("Commit" in p.message for p in found)


def test_what_happened_must_not_be_empty(tmp_path):
    found = problems(GOOD.replace("a run edited an applied migration.", ""), make_root(tmp_path))
    assert any("What happened" in p.message for p in found)


def test_problems_carry_the_line_number_of_the_entry(tmp_path):
    found = problems(GOOD.replace("a1b2c3d", "soon"), make_root(tmp_path))
    assert found[0].line == 5


def test_the_command_exits_1_on_problems_and_0_when_clean(tmp_path):
    root = make_root(tmp_path)
    (root / "docs").mkdir()
    file = root / "docs" / "lessons-learned.md"
    file.write_text(GOOD)
    script = FACTORY / "check_lessons.py"
    ok = subprocess.run([sys.executable, str(script)], cwd=root, capture_output=True, text=True)
    assert ok.returncode == 0
    assert "2 entries, 1 advisory" in ok.stdout
    file.write_text(GOOD.replace("a1b2c3d", "soon"))
    bad = subprocess.run([sys.executable, str(script)], cwd=root, capture_output=True, text=True)
    assert bad.returncode == 1
    assert "docs/lessons-learned.md:5" in bad.stdout


def test_an_example_inside_a_code_fence_is_not_an_entry(tmp_path):
    text = "# Lessons\n\n```\n## YYYY-MM-DD short title\n- Commit: the hash\n```\n"
    assert problems(text, tmp_path) == []
