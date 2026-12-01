"""rework_guard.py: a rework round fixes what the review named, and a person takes over after two.

Rules enforced by code: the round number comes from commits that carry a trailer, so a comment
cannot reset it; the cap is two; a rework changes only files named in kept blocker or major
findings, plus new test files; a pull request that touches files an unattended run may not touch is
never reworked.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import diffparse  # noqa: E402
import rework_guard as rg  # noqa: E402


def finding(file="app/a.py", severity="blocker", line=3):
    return {
        "file": file,
        "line": line,
        "rule": "R1",
        "severity": severity,
        "quote": "some quoted line",
        "message": "m",
    }


def verdict(v="fail", findings=None):
    return {"verdict": v, "findings": findings if findings is not None else [finding()]}


def pr_diff(*specs):
    out = ""
    for status, path in specs:
        if status == "A":
            out += f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,1 @@\n+x\n"  # noqa: E501
        else:
            out += f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1,1 +1,1 @@\n-a\n+b\n"  # noqa: E501
    return diffparse.parse(out)


def test_the_round_is_counted_from_trailers_in_commit_messages():
    msgs = [
        "Implement issue #1",
        "Rework\n\nFactory-Rework-Round: 1",
        "x\n\nFactory-Rework-Round: 2",
    ]
    assert rg.rounds_used(msgs) == 2
    assert rg.rounds_used(["a", "b"]) == 0


def test_a_trailer_must_be_a_whole_line_so_a_mention_in_prose_does_not_count():
    assert rg.rounds_used(["I will add Factory-Rework-Round: 1 later"]) == 0


def test_the_same_round_written_twice_counts_once():
    assert rg.rounds_used(["a\n\nFactory-Rework-Round: 1", "b\n\nFactory-Rework-Round: 1"]) == 1


def test_a_failing_verdict_with_findings_and_rounds_left_is_reworked():
    out = rg.next_step(verdict(), 0, pr_diff(("M", "app/a.py")))
    assert out["action"] == "rework" and out["round"] == 1 and out["named"] == ["app/a.py"]


def test_round_two_is_still_allowed_and_round_three_is_not():
    files = pr_diff(("M", "app/a.py"))
    assert rg.next_step(verdict(), 1, files)["round"] == 2
    cap = rg.next_step(verdict(), 2, files)
    assert cap["action"] == "needs_human" and "two" in cap["reason"]


def test_a_pass_needs_nothing():
    assert rg.next_step(verdict("pass", []), 0, pr_diff(("M", "app/a.py")))["action"] == "none"


@pytest.mark.parametrize("v", ["unusable", "weird", None])
def test_an_unusable_review_goes_to_a_person(v):
    out = rg.next_step({"verdict": v, "findings": []}, 0, pr_diff(("M", "app/a.py")))
    assert out["action"] == "needs_human"


def test_a_failing_verdict_with_only_minor_findings_goes_to_a_person():
    out = rg.next_step(verdict(findings=[finding(severity="minor")]), 0, pr_diff(("M", "app/a.py")))
    assert out["action"] == "needs_human"


def test_a_pull_request_touching_workflow_files_is_never_reworked_by_the_factory():
    files = pr_diff(("M", "app/a.py"), ("M", ".github/workflows/x.yml"))
    out = rg.next_step(verdict(), 0, files)
    assert out["action"] == "needs_human" and ".github/workflows/x.yml" in out["reason"]


def test_a_pull_request_that_edits_an_existing_test_is_never_reworked():
    out = rg.next_step(verdict(), 0, pr_diff(("M", "app/a.py"), ("M", "tests/test_a.py")))
    assert out["action"] == "needs_human"


def test_a_finding_in_a_file_the_factory_may_not_touch_goes_to_a_person():
    v = verdict(findings=[finding(file="factory/x.py")])
    out = rg.next_step(v, 0, pr_diff(("M", "factory/x.py")))
    assert out["action"] == "needs_human"


def test_named_files_come_only_from_blocker_and_major_findings():
    v = verdict(
        findings=[finding("app/a.py"), finding("app/b.py", "minor"), finding("app/c.py", "major")]
    )
    assert rg.named_files(v) == ["app/a.py", "app/c.py"]


# --- the delta check: what the rework agent actually changed ----


def test_changing_a_named_file_is_allowed():
    assert rg.check_delta([("M", "app/a.py")], ["app/a.py"])["ok"] is True


def test_changing_an_unnamed_file_is_a_violation():
    out = rg.check_delta([("M", "app/a.py"), ("M", "app/other.py")], ["app/a.py"])
    assert out["ok"] is False and out["violations"][0]["path"] == "app/other.py"


def test_a_new_test_file_is_allowed_even_though_no_finding_named_it():
    assert rg.check_delta([("M", "app/a.py"), ("A", "tests/test_fix.py")], ["app/a.py"])["ok"]


def test_a_new_file_outside_tests_is_not_allowed_unless_named():
    assert not rg.check_delta([("A", "app/new.py")], ["app/a.py"])["ok"]


def test_deleting_a_named_file_is_not_a_fix():
    assert not rg.check_delta([("D", "app/a.py")], ["app/a.py"])["ok"]


def test_an_empty_delta_is_a_violation_because_nothing_was_fixed():
    out = rg.check_delta([], ["app/a.py"])
    assert out["ok"] is False and "no file" in out["violations"][0]["reason"]


def test_cli_check_reads_git_status_of_a_checkout(tmp_path):
    def git(*a):
        subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    (tmp_path / "app").mkdir()
    (tmp_path / "app/a.py").write_text("a\n")
    (tmp_path / "app/b.py").write_text("b\n")
    git("add", "-A")
    git("commit", "-qm", "base")
    (tmp_path / "app/a.py").write_text("changed\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_x.py").write_text("t\n")
    v = tmp_path.parent / "v.json"
    v.write_text(json.dumps(verdict()))
    script = Path(__file__).resolve().parents[1] / "rework_guard.py"
    done = subprocess.run(
        [sys.executable, str(script), "check", "--repo", str(tmp_path), "--verdict", str(v)],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    (tmp_path / "app/b.py").write_text("sneaky\n")
    done = subprocess.run(
        [sys.executable, str(script), "check", "--repo", str(tmp_path), "--verdict", str(v)],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 1 and "app/b.py" in done.stdout


# ---- Module 9 security fixes: what changed comes from git ----------------------------------------
def test_the_changes_git_listed_decide_and_a_mode_or_a_missing_list_goes_to_a_person():
    def step(changes):
        return rg.next_step(verdict(), 0, rg.files_from_static({"changes": changes}))["action"]

    plain = {"path": "app/a.py", "status": "M", "old_mode": "100644", "new_mode": "100644"}
    assert step([plain]) == "rework"
    assert step([plain, {**plain, "path": ".github/workflows/caf\u00e9.yml"}]) == "needs_human"
    assert step([{**plain, "path": "docs/x", "status": "A", "old_mode": "000000",
                  "new_mode": "120000"}]) == "needs_human"  # fmt: skip
    for missing in (None, [], "text"):
        assert step(missing) == "needs_human"


def test_a_diff_header_nobody_can_read_goes_to_a_person():
    files = pr_diff(("M", "app/a.py")) + diffparse.parse('diff --git "a/app/\\303.py" "b/x"\n')
    assert rg.next_step(verdict(), 0, files)["action"] == "needs_human"


def test_cli_check_can_judge_a_tree(tmp_path):
    def git(*a):
        cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a]
        done = subprocess.run(cmd, cwd=tmp_path, check=True, capture_output=True, text=True)
        return done.stdout.strip()

    git("init", "-q")
    (tmp_path / "app").mkdir()
    (tmp_path / "app/a.py").write_text("a\n")
    git("add", "-A")
    git("commit", "-qm", "base")
    (tmp_path / "app/a.py").write_text("changed\n")
    git("add", "-A")
    tree = git("write-tree")
    (tmp_path / "app/later.py").write_text("not in the tree\n")
    v = tmp_path.parent / f"{tmp_path.name}.json"
    v.write_text(json.dumps(verdict()))
    script = Path(rg.__file__)
    cmd = [sys.executable, "-I", str(script), "check", "--repo", str(tmp_path), "--verdict"]
    assert subprocess.run([*cmd, str(v), "--tree", tree], capture_output=True).returncode == 0
    v.write_text(json.dumps(verdict(findings=[finding("app/other.py")])))
    assert subprocess.run([*cmd, str(v), "--tree", tree], capture_output=True).returncode == 1
