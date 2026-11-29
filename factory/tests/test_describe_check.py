"""describe_check.py: does the pull request description match the diff?

Deterministic code checks what code can: files named in the description against files changed, a
few claims (tests, migration, docs) against the paths, and for factory pull requests the evidence
block (present, for this commit, bound to this tree). What only a model or a person can check, and
what REVIEW.md rule R8 asks the reviewer for: whether a claim about behaviour is true, whether the
description leaves out a side effect, whether it matches what the ticket meant.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import describe_check as dc  # noqa: E402
import diffparse  # noqa: E402

HEAD = "a" * 40
TREE = "t" * 40


def mkdiff(*paths, status="M"):
    out = ""
    for p in paths:
        if status == "A":
            out += f"diff --git a/{p} b/{p}\nnew file mode 100644\n--- /dev/null\n+++ b/{p}\n"
            out += "@@ -0,0 +1,1 @@\n+x\n"
        else:
            out += f"diff --git a/{p} b/{p}\n--- a/{p}\n+++ b/{p}\n@@ -1,1 +1,1 @@\n-a\n+b\n"
    return out


def block(commit=HEAD, tree=TREE, bound="yes"):
    return (
        f"{dc.MARKER}\n## Factory evidence\n\n| Item | Value |\n|---|---|\n"
        f"| Commit | {commit} |\n\n### Holdout scenarios (run by the evaluate job)\n\n"
        f"| Item | Value |\n|---|---|\n| Verdict | pass |\n"
        f"| Tree the scenarios ran against | {tree} |\n| Tree of this commit | {tree} |\n"
        f"| Scenarios ran against this commit's files | {bound} |\n"
    )


def check(body, diff, branch="feature/x", repo_files=(), head=HEAD, tree=TREE):
    pr = {"title": "t", "body": body, "branch": branch}
    return dc.check(pr, diff, head, tree, set(repo_files))


def codes(result, severity=None):
    return {f["code"] for f in result["findings"] if severity in (None, f["severity"])}


def test_a_matching_description_is_ok():
    r = check(
        "Adds a seats-left total to `app/main.py` so the front desk sees it.", mkdiff("app/main.py")
    )
    assert r["state"] == "ok" and r["head"] == HEAD


def test_an_empty_description_is_a_mismatch():
    assert "empty_description" in codes(check("  ", mkdiff("app/a.py")), "error")


def test_naming_a_file_that_neither_exists_nor_changed_is_an_error():
    r = check("Fixes `app/bookngs.py`.", mkdiff("app/bookings.py"), repo_files=["app/bookings.py"])
    assert "names_missing_file" in codes(r, "error") and r["state"] == "mismatch"


def test_naming_an_existing_unchanged_file_is_only_a_warning():
    r = check(
        "See `docs/api.md`. Changes `app/a.py`.",
        mkdiff("app/a.py"),
        repo_files=["docs/api.md", "app/a.py"],
    )
    assert r["state"] == "ok" and "named_not_changed" in codes(r, "warn")


def test_routes_commands_and_prose_in_backticks_are_not_paths():
    body = "Adds `GET /api/x`, run `uv run pytest`, the `/api/y` route and `seats_remaining`."
    assert check(body, mkdiff("app/a.py"))["state"] == "ok"


def test_a_new_file_named_in_the_description_counts_as_changed():
    r = check("New `tests/test_new.py`.", mkdiff("tests/test_new.py", status="A"))
    assert r["state"] == "ok"


def test_a_high_tier_file_the_description_never_mentions_is_an_error():
    r = check("Tidies the booking code.", mkdiff("app/a.py", ".github/workflows/x.yml"))
    assert "unmentioned_high_tier_file" in codes(r, "error")


def test_a_high_tier_file_mentioned_by_basename_is_fine():
    r = check("Adds a timeout to x.yml.", mkdiff(".github/workflows/x.yml"))
    assert r["state"] == "ok"


def test_a_medium_file_never_mentioned_is_only_a_warning():
    r = check("Changes the booking path in the app.", mkdiff("app/a.py", "app/b.py"))
    assert r["state"] == "ok" and "unmentioned_file" in codes(r, "warn")


def test_claiming_new_tests_when_no_test_changed_is_an_error():
    r = check("Fixes the count in `app/a.py` and adds tests.", mkdiff("app/a.py"))
    assert "claims_tests_none_changed" in codes(r, "error")


def test_saying_no_tests_are_needed_is_not_a_claim():
    assert check("Rename in `app/a.py`; no new tests needed.", mkdiff("app/a.py"))["state"] == "ok"


def test_claiming_a_migration_without_one_is_an_error():
    r = check("Adds a migration for `app/a.py`.", mkdiff("app/a.py"))
    assert "claims_migration_none_changed" in codes(r, "error")


def test_claiming_a_docs_update_without_one_is_an_error():
    r = check("Updates the docs and `app/a.py`.", mkdiff("app/a.py"))
    assert "claims_docs_none_changed" in codes(r, "error")


def test_claims_inside_the_evidence_block_are_not_read_as_claims():
    body = "Changes `app/a.py`.\n\n" + block() + "\nThe agent says it added tests.\n"
    assert check(body, mkdiff("app/a.py"), branch="factory/issue-1")["state"] == "ok"


# --- the evidence block, for factory pull requests ----


def test_a_factory_pull_request_without_the_evidence_block_is_an_error():
    r = check("Closes #1. Changes `app/a.py`.", mkdiff("app/a.py"), branch="factory/issue-1")
    assert "evidence_missing" in codes(r, "error")


def test_a_pull_request_that_is_not_from_the_factory_needs_no_block():
    assert check("Changes `app/a.py`.", mkdiff("app/a.py"))["state"] == "ok"


def test_a_block_for_another_commit_is_stale():
    body = "Changes `app/a.py`.\n\n" + block(commit="c" * 40)
    r = check(body, mkdiff("app/a.py"), branch="factory/issue-1")
    assert "evidence_stale" in codes(r, "error")


def test_a_block_whose_tree_is_not_this_commits_tree_is_unbound():
    body = "Changes `app/a.py`.\n\n" + block(tree="u" * 40)
    r = check(body, mkdiff("app/a.py"), branch="factory/issue-1")
    assert "evidence_unbound" in codes(r, "error")


def test_a_block_that_says_the_scenarios_did_not_run_on_these_files_is_unbound():
    body = "Changes `app/a.py`.\n\n" + block(bound="NO: the scenarios ran against tree x")
    r = check(body, mkdiff("app/a.py"), branch="factory/issue-1")
    assert "evidence_unbound" in codes(r, "error")


def test_a_good_block_passes():
    body = "Changes `app/a.py`.\n\n" + block()
    assert check(body, mkdiff("app/a.py"), branch="factory/issue-1")["state"] == "ok"


# --- replacing the block after a rework round ----


def test_splice_replaces_the_old_block_and_keeps_the_text_before_it():
    old = "Closes #1\n\nOpened by the factory.\n\n" + block(commit="c" * 40)
    new = dc.splice_evidence(old, block())
    assert new.startswith("Closes #1\n\nOpened by the factory.\n\n")
    assert new.count(dc.MARKER) == 1 and HEAD in new and "c" * 40 not in new


def test_splice_adds_the_block_when_there_was_none():
    assert dc.splice_evidence("Plain text.", block()).count(dc.MARKER) == 1


def test_splice_keeps_text_that_follows_another_marker():
    old = "A\n\n" + block(commit="c" * 40) + "\n<!-- other -->\nkeep me\n"
    new = dc.splice_evidence(old, block())
    assert "keep me" in new and new.count(dc.MARKER) == 1


def test_the_parser_reads_the_files_of_a_diff_object_too():
    assert (
        dc.check(
            {"title": "t", "body": "x" * 30, "branch": "b"}, mkdiff("docs/a.md"), HEAD, TREE, set()
        )["state"]
        == "ok"
    )
    assert diffparse.parse(mkdiff("docs/a.md"))


def test_a_file_named_by_its_name_alone_matches_the_changed_file_with_that_name():
    # Found live: a description that says `admission.yml` for .github/workflows/admission.yml was
    # reported as naming a file that does not exist.
    r = check("Pins the actions in `admission.yml`.", mkdiff(".github/workflows/admission.yml"))
    assert r["state"] == "ok" and not codes(r, "error")


def test_a_bare_name_of_an_unchanged_existing_file_is_only_a_warning():
    r = check(
        "Changes `app/a.py`; see `api.md` too.",
        mkdiff("app/a.py"),
        repo_files=["docs/api.md", "app/a.py"],
    )
    assert r["state"] == "ok" and "named_not_changed" in codes(r, "warn")


def test_a_bare_name_that_matches_nothing_is_still_an_error():
    r = check("Changes `nothing.py`.", mkdiff("app/a.py"), repo_files=["app/a.py"])
    assert "names_missing_file" in codes(r, "error")


def test_the_name_of_an_action_is_not_taken_for_a_file():
    # Found live: `actions/checkout` in a description of a workflow change was reported as a file
    # that does not exist. Only a name with a file extension is checked as a file.
    body = "Pins `actions/checkout` and `actions/setup-python` in `admission.yml`."
    r = check(body, mkdiff(".github/workflows/admission.yml"))
    assert r["state"] == "ok"


def test_a_directory_in_backticks_is_not_checked_either():
    assert (
        check("Moves things under `app/` and edits `app/a.py`.", mkdiff("app/a.py"))["state"]
        == "ok"
    )
