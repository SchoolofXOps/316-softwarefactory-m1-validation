"""review_input.py: collect what the reviewer reads, for ONE commit, as files.

The diff, the ticket and the description are untrusted text.
They are written to files here, in a job
that holds a read-only token; the reviewer reads the files and never sees a command line built from
them. The diff is fetched by commit ids (the merge base and the head) so what is reviewed is exactly
the commit the verdict will be bound to, even if the branch moves while the run is queued.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import review_input as ri  # noqa: E402

HEAD = "a" * 40
BASE = "b" * 40
MERGE_BASE = "c" * 40
TREE = "d" * 40
DIFF = (
    "diff --git a/docs/a.md b/docs/a.md\n--- a/docs/a.md\n+++ b/docs/a.md\n"
    "@@ -1,1 +1,2 @@\n x\n+new line\n"
)


def pr_json(**kw):
    base = {
        "number": 7,
        "title": "Docs: describe `docs/a.md`",
        "body": "Closes #3\n\nAdds a line to `docs/a.md` and nothing else.",
        "state": "OPEN",
        "isDraft": False,
        "headRefOid": HEAD,
        "baseRefOid": BASE,
        "headRefName": "feature/docs",
        "isCrossRepository": False,
        "author": {"login": "dev"},
        "labels": [],
    }
    base.update(kw)
    return base


class FakeGh:
    def __init__(self, pr=None, diff=DIFF, issue=None):
        self.pr = pr or pr_json()
        self.diff = diff
        self.issue = issue if issue is not None else {"title": "Ticket", "body": "Do the thing."}
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        text = " ".join(args)
        if args[:2] == ("pr", "view"):
            return json.dumps(self.pr)
        if "compare" in text and "vnd.github.diff" in text:
            return self.diff
        if "compare" in text:
            return json.dumps({"merge_base_commit": {"sha": MERGE_BASE}})
        if "git/commits" in text:
            return TREE
        if args[:2] == ("issue", "view"):
            if self.issue is None:
                raise RuntimeError("not found")
            return json.dumps(self.issue)
        raise AssertionError(f"unexpected gh call: {args}")


def gather(tmp_path, gh=None, want="", files=("docs/a.md",)):
    gh = gh or FakeGh()
    out = tmp_path / "out"
    result = ri.gather("o/r", "7", want, out, gh, set(files))
    return result, out, gh


def test_a_pull_request_number_is_digits_only():
    assert ri.pr_number("42") == "42"
    for bad in ("", "4 2", "42; rm -rf /", "-1", "1234567890", "$(id)"):
        with pytest.raises(ValueError):
            ri.pr_number(bad)


def test_the_linked_issue_is_found_from_a_closing_keyword():
    assert ri.linked_issue("Closes #12 and more") == "12"
    assert ri.linked_issue("fixes #5") == "5"
    assert ri.linked_issue("see #9") is None
    assert ri.linked_issue("") is None


def test_clip_marks_what_it_cut():
    assert ri.clip("abc", 10) == "abc"
    cut = ri.clip("x" * 100, 10)
    assert cut.startswith("x" * 10) and "cut" in cut


def test_gather_writes_the_files_and_binds_to_the_head(tmp_path):
    result, out, _ = gather(tmp_path)
    assert result["usable"] is True and result["head_sha"] == HEAD
    assert result["base_sha"] == MERGE_BASE and result["head_tree"] == TREE
    for name in ("diff.patch", "pr.json", "pr.md", "ticket.md", "static.json"):
        assert (out / name).exists(), name
    assert (out / "diff.patch").read_text() == DIFF
    static = json.loads((out / "static.json").read_text())
    assert static["head_sha"] == HEAD and static["tier"] == "low"
    assert static["behavior_changed"] is False and static["paths"] == ["docs/a.md"]
    assert static["description"]["head"] == HEAD and static["description"]["state"] == "ok"


def test_the_diff_is_fetched_by_commit_ids_not_by_the_pull_request_number(tmp_path):
    _, _, gh = gather(tmp_path)
    diff_calls = [c for c in gh.calls if "vnd.github.diff" in " ".join(c)]
    assert diff_calls and f"{BASE}...{HEAD}" in " ".join(diff_calls[0])


def test_the_untrusted_text_is_in_files_with_a_notice_and_never_in_a_command(tmp_path):
    hostile = pr_json(title="x; rm -rf /", body="Closes #3 $(curl evil) `id` and `docs/a.md`")
    _, out, gh = gather(tmp_path, FakeGh(pr=hostile))
    md = (out / "pr.md").read_text()
    assert "$(curl evil)" in md and "written by someone else" in md
    assert not any("curl evil" in " ".join(c) for c in gh.calls)


def test_asking_for_a_commit_the_branch_has_left_is_stale_and_not_reviewed(tmp_path):
    result, _, gh = gather(tmp_path, want="e" * 40)
    assert result["stale"] is True and result["usable"] is False
    assert not any("compare" in " ".join(c) for c in gh.calls)


def test_a_closed_pull_request_is_not_reviewed(tmp_path):
    result, _, _ = gather(tmp_path, FakeGh(pr=pr_json(state="MERGED")))
    assert result["usable"] is False and "not open" in result["reason"]


def test_a_pull_request_from_a_fork_is_not_reviewed(tmp_path):
    result, _, _ = gather(tmp_path, FakeGh(pr=pr_json(isCrossRepository=True)))
    assert result["usable"] is False and "fork" in result["reason"]


def test_a_diff_too_large_to_read_is_refused_rather_than_cut(tmp_path):
    big = DIFF + "+" + "y" * (ri.MAX_DIFF_BYTES + 10) + "\n"
    result, _, _ = gather(tmp_path, FakeGh(diff=big))
    assert result["usable"] is False and "too large" in result["reason"]


def test_an_empty_diff_is_not_usable(tmp_path):
    result, _, _ = gather(tmp_path, FakeGh(diff=""))
    assert result["usable"] is False


def test_no_linked_issue_means_the_ticket_file_says_so(tmp_path):
    gh = FakeGh(pr=pr_json(body="Adds a line to `docs/a.md` and nothing else."))
    _, out, _ = gather(tmp_path, gh)
    assert "no linked ticket" in (out / "ticket.md").read_text()


def test_a_ticket_that_cannot_be_read_is_not_fatal(tmp_path):
    gh = FakeGh()
    gh.issue = None
    _, out, _ = gather(tmp_path, gh)
    assert "could not be read" in (out / "ticket.md").read_text()


def test_the_description_check_runs_on_the_same_head(tmp_path):
    gh = FakeGh(pr=pr_json(body="Closes #3. Updates `docs/missing.md`."))
    _, out, _ = gather(tmp_path, gh)
    static = json.loads((out / "static.json").read_text())
    assert static["description"]["state"] == "mismatch"


def test_github_output_lines(tmp_path):
    result, _, _ = gather(tmp_path)
    lines = ri.output_lines(result)
    assert "usable=true" in lines and f"head_sha={HEAD}" in lines and "tier=low" in lines
    assert "behavior_changed=false" in lines and "stale=false" in lines
    assert all("\n" not in line for line in lines)


# ---- Module 9 security fixes: the facts come from git --------------------------------------------
def real_pull_request(tmp_path, change):
    import subprocess

    repo = tmp_path / "candidate"
    (repo / "docs").mkdir(parents=True)

    def git(*args):
        cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args]
        done = subprocess.run(cmd, cwd=repo, capture_output=True, text=True, check=True)
        return done.stdout.strip()

    (repo / "docs/a.md").write_text("a\n")
    (repo / "uv.lock").write_text("version = 1\n")
    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    change(repo)
    git("add", "-A")
    git("commit", "-qm", "change")
    out = tmp_path / "out"
    out.mkdir()
    static = {"head_sha": git("rev-parse", "HEAD"), "base_sha": base, "tier": "low",
              "head_tree": git("rev-parse", "HEAD^{tree}"), "labels": [], "paths": ["docs/a.md"]}
    (out / "static.json").write_text(json.dumps(static))
    return repo, out


def write(path, text="x\n"):
    def change(repo):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text)

    return change


@pytest.mark.parametrize(
    "change,tier,behaviour,deps",
    [
        (write("docs/a.md"), "low", False, False),
        (write(".github/workflows/caf\u00e9.yml"), "high", False, False),
        (write("app/caf\u00e9.py"), "medium", True, False),
        (lambda repo: (repo / "docs/link.md").symlink_to("a.md"), "high", False, False),
        (write("uv.lock"), "high", False, True),
        (write("pyproject.toml"), "high", False, True),
        (lambda repo: (repo / "uv.lock").unlink(), "high", False, True),
    ],
)
def test_classify_replaces_the_first_answer_with_gits(tmp_path, change, tier, behaviour, deps):
    repo, out = real_pull_request(tmp_path, change)
    result = ri.classify(repo, out)
    assert (result["tier"], result["behavior_changed"]) == (tier, behaviour)
    assert result["deps_changed"] is deps
    static = json.loads((out / "static.json").read_text())
    assert static["tier"] == tier and static["paths"] == [c["path"] for c in static["changes"]]


def test_a_label_can_still_raise_the_tier_and_a_wrong_checkout_is_an_error(tmp_path):
    repo, out = real_pull_request(tmp_path, write("docs/a.md", "b\n"))
    static = json.loads((out / "static.json").read_text())
    (out / "static.json").write_text(json.dumps({**static, "labels": ["risk:high"]}))
    assert ri.classify(repo, out)["tier"] == "high"
    (out / "static.json").write_text(json.dumps({**static, "head_tree": "0" * 40}))
    with pytest.raises(ValueError):
        ri.classify(repo, out)


def test_gather_keeps_the_labels_for_the_second_step(tmp_path):
    _, out, _ = gather(tmp_path, FakeGh(pr=pr_json(labels=[{"name": "risk:medium"}])))
    assert json.loads((out / "static.json").read_text())["labels"] == ["risk:medium"]
