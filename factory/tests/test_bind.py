"""bind.py ties the result of the holdout scenarios to the exact change that will be published.

The scenarios run against a working tree: the base commit with the agent's patch applied. The
pull request is a commit made later, in another job. These tests pin what makes the two the same:
the sha256 of the patch file and the git tree id of the files. The commit id cannot be used: it
does not exist yet when the scenarios run.
"""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "bind.py"
sys.path.insert(0, str(SCRIPT.parent))

import bind  # noqa: E402


def git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "user.email", "t@example.invalid")
    git(r, "config", "user.name", "t")
    (r / "app").mkdir()
    (r / "app" / "main.py").write_text("x = 1\n")
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "base")
    return r


@pytest.fixture
def patch(repo, tmp_path):
    """A patch made the way the workflow makes it, from a throw-away clone."""
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(repo), str(clone)], check=True)
    (clone / "app" / "main.py").write_text("x = 2\n")
    (clone / "app" / "new.py").write_text("y = 1\n")
    git(clone, "add", "-A")
    p = tmp_path / "change.patch"
    p.write_text(git(clone, "diff", "--cached", "--binary"))
    return p


def test_apply_reports_base_patch_hash_and_tree(repo, patch):
    result = bind.apply_patch(repo, patch)
    assert result["base"] == git(repo, "rev-parse", "HEAD").strip()
    assert result["patch_sha256"] == hashlib.sha256(patch.read_bytes()).hexdigest()
    assert result["tree"] == git(repo, "write-tree").strip()


def test_the_tree_of_the_applied_patch_is_the_tree_of_the_commit_publish_will_make(repo, patch):
    result = bind.apply_patch(repo, patch)
    git(repo, "commit", "-q", "-m", "Implement issue")
    assert git(repo, "rev-parse", "HEAD^{tree}").strip() == result["tree"]


def test_a_patch_that_does_not_apply_is_an_error_not_a_binding(repo, tmp_path):
    bad = tmp_path / "bad.patch"
    bad.write_text(
        "diff --git a/nothing b/nothing\n--- a/nothing\n+++ b/nothing\n@@ -1 +1 @@\n-a\n+b\n"
    )
    with pytest.raises(bind.BindError):
        bind.apply_patch(repo, bad)


def test_decide_passes_only_when_scenarios_passed_on_this_exact_tree(repo, patch):
    binding = bind.apply_patch(repo, patch)
    holdout = {
        "verdict": "pass",
        "isolation": "container",
        "candidate": {"tree": binding["tree"], "tree_unchanged_during_run": True},
    }
    assert bind.decide(binding, holdout) == ("pass", "")


def test_decide_fails_when_the_scenarios_ran_against_a_different_tree(repo, patch):
    binding = bind.apply_patch(repo, patch)
    holdout = {
        "verdict": "pass",
        "isolation": "container",
        "candidate": {"tree": "0" * 40, "tree_unchanged_during_run": True},
    }
    verdict, why = bind.decide(binding, holdout)
    assert verdict == "fail"
    assert "different" in why


def test_decide_fails_when_the_scenarios_failed(repo, patch):
    binding = bind.apply_patch(repo, patch)
    holdout = {
        "verdict": "fail",
        "candidate": {"tree": binding["tree"], "tree_unchanged_during_run": True},
    }
    assert bind.decide(binding, holdout)[0] == "fail"


def test_decide_fails_when_the_candidate_changed_its_files_while_it_ran(repo, patch):
    binding = bind.apply_patch(repo, patch)
    holdout = {
        "verdict": "pass",
        "isolation": "container",
        "candidate": {"tree": binding["tree"], "tree_unchanged_during_run": False},
    }
    assert bind.decide(binding, holdout)[0] == "fail"


def test_decide_fails_when_there_is_no_result(repo, patch):
    binding = bind.apply_patch(repo, patch)
    assert bind.decide(binding, {})[0] == "fail"
    assert bind.decide(binding, None)[0] == "fail"


def test_publish_check_accepts_the_same_patch_on_the_same_base(repo, patch, tmp_path):
    binding = bind.apply_patch(repo, patch)
    git(repo, "reset", "-q", "--hard")  # the publish job starts from a clean checkout
    git(repo, "clean", "-fdq")
    bind.apply_patch(repo, patch)
    git(repo, "commit", "-q", "-m", "Implement issue")
    bind.verify_published(repo, binding, patch)  # no exception


def test_publish_check_refuses_a_patch_that_is_not_the_one_that_was_evaluated(repo, patch):
    binding = bind.apply_patch(repo, patch)
    git(repo, "reset", "-q", "--hard")
    git(repo, "clean", "-fdq")
    changed = patch.read_text().replace("y = 1", "y = 99")
    patch.write_text(changed)
    with pytest.raises(bind.BindError, match="patch"):
        bind.verify_published(repo, binding, patch)


def test_publish_check_refuses_a_commit_whose_tree_is_not_the_one_that_was_evaluated(repo, patch):
    binding = bind.apply_patch(repo, patch)
    git(repo, "reset", "-q", "--hard")
    git(repo, "clean", "-fdq")
    bind.apply_patch(repo, patch)
    (repo / "app" / "extra.py").write_text("sneaked = True\n")  # something added after the check
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "Implement issue")
    with pytest.raises(bind.BindError, match="tree"):
        bind.verify_published(repo, binding, patch)


def test_publish_check_refuses_when_the_base_moved_between_the_jobs(repo, patch):
    binding = bind.apply_patch(repo, patch)
    git(repo, "reset", "-q", "--hard")
    git(repo, "clean", "-fdq")
    (repo / "README.md").write_text("someone merged something\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "main moved")
    bind.apply_patch(repo, patch)
    git(repo, "commit", "-q", "-m", "Implement issue")
    with pytest.raises(bind.BindError):
        bind.verify_published(repo, binding, patch)


def test_cli_apply_writes_binding_json(repo, patch, tmp_path):
    out = tmp_path / "binding.json"
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "apply", "--patch", str(patch), "--out", str(out)],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(out.read_text())["tree"] == git(repo, "write-tree").strip()


def test_cli_decide_exit_codes_and_outputs(repo, patch, tmp_path):
    binding = bind.apply_patch(repo, patch)
    (tmp_path / "binding.json").write_text(json.dumps(binding))
    (tmp_path / "holdout.json").write_text(
        json.dumps(
            {
                "verdict": "pass",
        "isolation": "container",
                "candidate": {"tree": binding["tree"], "tree_unchanged_during_run": True},
            }
        )
    )
    gh_out = tmp_path / "gh_output"
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "decide",
            "--binding",
            str(tmp_path / "binding.json"),
            "--holdout",
            str(tmp_path / "holdout.json"),
            "--github-output",
            str(gh_out),
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    assert "verdict=pass" in gh_out.read_text()
    (tmp_path / "holdout.json").write_text(
        json.dumps(
            {
                "verdict": "pass",
                "isolation": "container",
                "candidate": {"tree": "1" * 40, "tree_unchanged_during_run": True},
            }
        )
    )
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "decide",
            "--binding",
            str(tmp_path / "binding.json"),
            "--holdout",
            str(tmp_path / "holdout.json"),
            "--github-output",
            str(gh_out),
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 1
    assert "verdict=fail" in gh_out.read_text()


# --- Module 9 -----------------------------------------------------------------------------------


@pytest.mark.parametrize("isolation", [None, "process", "", "Container", True])
def test_a_pass_without_container_isolation_is_a_fail(repo, patch, isolation):
    binding = bind.apply_patch(repo, patch)
    holdout = {
        "verdict": "pass",
        "isolation": isolation,
        "candidate": {"tree": binding["tree"], "tree_unchanged_during_run": True},
    }
    verdict, why = bind.decide(binding, holdout)
    assert verdict == "fail" and "container" in why


def run_bind(cwd, *args):
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), *args], cwd=cwd, capture_output=True, text=True
    )


def test_the_repository_is_named_so_the_script_can_run_from_a_trusted_folder(repo, patch, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    out = tmp_path / "binding.json"
    common = ["--repo", str(repo), "--patch", str(patch)]
    done = run_bind(elsewhere, "apply", *common, "--out", str(out), "--expect-tree", "0" * 40)
    assert done.returncode == 2 and not out.exists()  # not the tree the gates ran on
    git(repo, "reset", "-q", "--hard")
    tree = bind.apply_patch(repo, patch)["tree"]
    git(repo, "reset", "-q", "--hard")
    done = run_bind(elsewhere, "apply", *common, "--out", str(out), "--expect-tree", tree)
    assert done.returncode == 0, done.stderr
    git(repo, "commit", "-q", "-m", "Implement issue")
    done = run_bind(elsewhere, "verify-published", *common, "--binding", str(out))
    assert done.returncode == 0, done.stderr


def test_an_empty_expected_tree_is_refused(repo, patch, tmp_path):
    done = run_bind(
        tmp_path, "apply", "--repo", str(repo), "--patch", str(patch),
        "--out", str(tmp_path / "b.json"), "--expect-tree", "",
    )  # fmt: skip
    assert done.returncode == 2


# --- Module 14 security review H1: "not applicable" is not a pass ---------------------------------


def holdout_with(tree, **cats):
    counts = {"passed": 0, "failed": 0, "errored": 0, "not_applicable": 0}
    categories = {
        name: {**counts, **({"passed": c} if isinstance(c, int) else c)} for name, c in cats.items()
    }
    return {
        "verdict": "pass",
        "isolation": "container",
        "candidate": {"tree": tree, "tree_unchanged_during_run": True},
        "categories": categories,
    }


B = {"tree": "t" * 40}


def test_an_expected_category_that_ran_nothing_fails():
    holdout = holdout_with("t" * 40, contract=3, feature={"not_applicable": 5})
    assert bind.decide(B, holdout, expect=["feature"])[0] == "fail"


def test_an_expected_category_with_any_not_applicable_fails():
    holdout = holdout_with("t" * 40, contract=3, feature={"passed": 4, "not_applicable": 1})
    verdict, why = bind.decide(B, holdout, expect=["feature"])
    assert verdict == "fail" and "feature" in why


def test_an_expected_category_that_is_missing_fails():
    assert bind.decide(B, holdout_with("t" * 40, contract=3), expect=["feature"])[0] == "fail"


def test_an_expected_category_that_passed_in_full_passes():
    holdout = holdout_with("t" * 40, contract=3, feature=5)
    assert bind.decide(B, holdout, expect=["feature"]) == ("pass", "")
    assert bind.decide(B, holdout, expect=["feature", "contract"]) == ("pass", "")
    assert bind.decide(B, holdout, expect=[]) == ("pass", "")


def test_without_an_expectation_a_category_that_only_ran_not_applicable_is_incomplete():
    holdout = holdout_with("t" * 40, contract=3, feature={"not_applicable": 5})
    verdict, why = bind.decide(B, holdout)
    assert verdict == "incomplete" and "feature" in why


def test_without_an_expectation_a_category_with_passes_is_not_incomplete():
    holdout = holdout_with("t" * 40, contract=3, feature={"passed": 4, "not_applicable": 1})
    assert bind.decide(B, holdout) == ("pass", "")


def test_a_failing_holdout_stays_a_failure_even_with_nothing_applicable():
    holdout = holdout_with("t" * 40, feature={"not_applicable": 5})
    holdout["verdict"] = "fail"
    assert bind.decide(B, holdout)[0] == "fail"


def test_the_cli_reads_expect_and_exits_one_for_an_incomplete_gate(tmp_path):
    binding = tmp_path / "b.json"
    binding.write_text(json.dumps(B))
    hold = tmp_path / "h.json"
    hold.write_text(json.dumps(holdout_with("t" * 40, feature={"not_applicable": 5})))
    out = tmp_path / "out"
    base = ["--binding", str(binding), "--holdout", str(hold), "--github-output", str(out)]
    assert bind.main(["decide", *base]) == 1
    assert "verdict=incomplete" in out.read_text()
    hold.write_text(json.dumps(holdout_with("t" * 40, feature=5)))
    assert bind.main(["decide", *base, "--expect", "feature"]) == 0
    assert bind.main(["decide", *base, "--expect", "feature,other"]) == 1


@pytest.mark.parametrize("bad", ["Feature", "a b", "a;b", "x" * 41, "../x", "a,,b"])
def test_the_cli_refuses_an_expect_value_that_is_not_a_category_name(tmp_path, bad):
    binding = tmp_path / "b.json"
    binding.write_text(json.dumps(B))
    hold = tmp_path / "h.json"
    hold.write_text(json.dumps(holdout_with("t" * 40, feature=5)))
    argv = ["decide", "--binding", str(binding), "--holdout", str(hold), "--expect", bad]
    assert bind.main(argv) == 2
