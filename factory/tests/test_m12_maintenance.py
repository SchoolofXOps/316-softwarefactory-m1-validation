"""Module 12: the trusted pieces around the three maintenance workflows.

explore_result.py  which tickets the explore run may read, and how its reply becomes ONE label
                   from a fixed set and a comment. The agent never writes a label itself.
retro_gate.py      when a retro runs (throttled: one merged pull request in N), and never for a
                   maintenance pull request, so its own merge cannot start the next one.
changed_paths.py   --only: a patch may change exactly the named files and nothing else.
merge_policy.py    a change to the factory's own instructions always needs a person, whatever the
                   risk tier says and whatever task class is allowed to merge on its own.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "factory"))
import changed_paths  # noqa: E402
import explore_result as er  # noqa: E402
import merge_policy  # noqa: E402
import policy_facts  # noqa: E402
import protected_paths  # noqa: E402
import retro_gate  # noqa: E402
import rework_guard  # noqa: E402

# --- explore: which tickets -----------------------------------------------------------------------


def issue(labels, state="open", author="learner"):
    return {"state": state, "labels": [{"name": x} for x in labels], "user": {"login": author}}


@pytest.mark.parametrize(
    "labels,role,go",
    [
        (["source:monitor"], "admin", True),
        (["source:feedback"], "write", True),
        (["source:feedback", "needs-human"], "write", True),  # admission's hold is not triage
        ([], "admin", False),  # not from a ticket source
        (["source:monitor"], "read", False),  # the author cannot write
        (["source:monitor"], "triage", False),
        (["source:monitor", "explored"], "admin", False),  # already explored
        (["source:factory"], "admin", False),  # about the factory's own runs
        (["source:monitor", "source:factory"], "admin", False),
    ],
)
def test_explore_runs_only_on_new_tickets_from_a_source_filed_by_a_writer(labels, role, go):
    assert er.gate(issue(labels), role)["go"] is go


def test_explore_skips_a_closed_ticket():
    assert er.gate(issue(["source:monitor"], state="closed"), "admin")["go"] is False


# --- explore: the reply ---------------------------------------------------------------------------


def reply(**fields):
    base = {
        "label": "easy",
        "reproduced": True,
        "summary": "GET /api/bookings returns no starts_on, so the page cannot show it.",
        "evidence": ["app/main.py:93 the SELECT names no starts_on column"],
        "files": ["app/main.py"],
    }
    base.update(fields)
    return json.dumps(base)


def test_a_good_reply_gives_one_label_from_the_fixed_set():
    result = er.parse(reply(), ROOT)
    assert result["label"] == "easy" and result["usable"] is True
    assert result["files"] == ["app/main.py"]


def test_the_reply_may_sit_in_a_fenced_block_after_some_words():
    text = "Here is my answer.\n```json\n" + reply(label="not-a-bug") + "\n```\n"
    assert er.parse(text, ROOT)["label"] == "not-a-bug"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not json",
        reply(label="factory:build"),
        reply(label="merge-it"),
        reply(label=["easy"]),
        reply(reproduced="yes"),
        reply(evidence="one string"),
        reply(summary=""),
    ],
)
def test_anything_else_is_needs_human_and_not_usable(text):
    result = er.parse(text, ROOT)
    assert result["label"] == "needs-human" and result["usable"] is False


def test_named_files_must_exist_in_the_repository_and_stay_inside_it():
    result = er.parse(reply(files=["app/main.py", "../etc/passwd", "/etc/hosts", "nope.py"]), ROOT)
    assert result["files"] == ["app/main.py"]


def test_long_text_is_cut_and_workflow_commands_are_defused():
    result = er.parse(reply(summary="::error::x\n" + "y" * 5000, evidence=["e"] * 20), ROOT)
    assert len(result["summary"]) <= er.MAX_TEXT
    assert not any(line.lstrip().startswith("::") for line in result["summary"].splitlines())
    assert len(result["evidence"]) == er.MAX_EVIDENCE


def test_the_labels_the_trusted_step_may_write_never_include_a_build_label():
    assert er.LABELS == {"easy", "needs-human", "not-a-bug"}
    assert er.labels_to_add({"label": "easy"}) == ["easy", "explored"]
    assert "factory:build" not in er.LABELS | {er.EXPLORED}


def test_the_comment_is_fixed_words_around_the_scanned_result():
    text = er.render(er.parse(reply(), ROOT), run_url="https://example.invalid/run/1")
    assert text.startswith(er.MARKER)
    assert "`easy`" in text and "https://example.invalid/run/1" in text
    assert "factory:build" in text  # it tells the person what to do next, it does not do it
    unusable = er.render(er.parse("garbage", ROOT), run_url="u")
    assert "no usable answer" in unusable


# --- retro: when ----------------------------------------------------------------------------------


def pr(number, labels=(), branch="factory/issue-1", merged_at="2026-12-03T10:00:00Z"):
    return {"number": number, "labels": [{"name": x} for x in labels], "head": {"ref": branch},
            "merged_at": merged_at, "created_at": merged_at}  # fmt: skip


def test_a_retro_runs_after_every_nth_merged_pull_request():
    merged = [pr(n, merged_at=f"2026-12-03T10:0{n}:00Z") for n in range(1, 4)]
    assert retro_gate.decide(merged[-1], merged, last_retro_at=None, open_retros=0, every=1)["go"]
    assert retro_gate.decide(merged[-1], merged, last_retro_at=None, open_retros=0, every=3)["go"]
    out = retro_gate.decide(merged[-1], merged, last_retro_at=None, open_retros=0, every=10)
    assert out["go"] is False and "3 of 10" in out["reason"]


def test_only_merges_after_the_last_retro_count():
    merged = [pr(n, merged_at=f"2026-12-03T10:0{n}:00Z") for n in range(1, 6)]
    out = retro_gate.decide(merged[-1], merged, "2026-12-03T10:03:30Z", open_retros=0, every=3)
    assert out["go"] is False and "2 of 3" in out["reason"]


@pytest.mark.parametrize(
    "labels,branch",
    [
        (["factory:retro"], "factory/retro-12"),
        (["factory:ratchet"], "factory/ratchet-app-bookings"),
        (["factory:no-chain"], "anything"),
        ([], "factory/retro-12"),  # the label was taken off: the branch still says what it is
        ([], "factory/ratchet-x"),
    ],
)
def test_a_maintenance_pull_request_never_starts_a_retro(labels, branch):
    this = pr(9, labels, branch)
    out = retro_gate.decide(this, [this], last_retro_at=None, open_retros=0, every=1)
    assert out["go"] is False and "maintenance" in out["reason"]


def test_maintenance_merges_do_not_count_towards_the_throttle():
    merged = [pr(1), pr(2, ["factory:ratchet"], "factory/ratchet-a"), pr(3)]
    out = retro_gate.decide(merged[-1], merged, last_retro_at=None, open_retros=0, every=3)
    assert out["go"] is False and "2 of 3" in out["reason"]


def test_one_proposal_at_a_time():
    this = pr(4)
    out = retro_gate.decide(this, [this], last_retro_at=None, open_retros=1, every=1)
    assert out["go"] is False and "open" in out["reason"]


def test_no_merged_pull_request_means_no_retro():
    out = retro_gate.decide(None, [], last_retro_at=None, open_retros=0, every=1)
    assert out["go"] is False


def test_the_throttle_is_a_parameter_with_the_real_value_as_default():
    assert retro_gate.REAL_EVERY == 10
    args = retro_gate.build_parser().parse_args(["decide", "--pr-json", "p", "--merged-json", "m"])
    assert args.every == 10


# --- changed_paths --only -------------------------------------------------------------------------


def git(repo, *args, data=None):
    return subprocess.run(["git", *args], cwd=repo, input=data, capture_output=True, check=True)


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q")
    git(r, "config", "user.email", "t@example.invalid")
    git(r, "config", "user.name", "t")
    (r / "AGENTS.md").write_text("# Rules\n\n- one\n")
    (r / "app").mkdir()
    (r / "app/bookings.py").write_text("x = 1\n")
    (r / "factory").mkdir()
    (r / "factory/strict-exceptions.txt").write_text("app/bookings.py\n")
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "base")
    return r


def patch_of(repo, edits):
    for name, text in edits.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    git(repo, "add", "-A")
    diff = git(repo, "diff", "--cached", "--binary").stdout
    git(repo, "reset", "-q", "--hard")
    git(repo, "clean", "-qfd")
    return diff


def judge(repo, tmp_path, diff, only, max_lines=0, apply=False):
    path = tmp_path / "p.patch"
    path.write_bytes(diff)
    return changed_paths.check_patch(repo, path, apply=apply, only=only, max_lines=max_lines)


def test_only_allows_a_change_to_the_named_policy_file(repo, tmp_path):
    diff = patch_of(repo, {"AGENTS.md": "# Rules\n\n- one\n- two\n"})
    result = judge(repo, tmp_path, diff, only=["AGENTS.md"])
    assert result["ok"] is True and result["changed"] == ["AGENTS.md"]


def test_only_refuses_any_other_file(repo, tmp_path):
    diff = patch_of(repo, {"AGENTS.md": "# Rules\n- two\n", "app/bookings.py": "x = 2\n"})
    result = judge(repo, tmp_path, diff, only=["AGENTS.md"])
    assert result["ok"] is False
    assert [v["path"] for v in result["violations"]] == ["app/bookings.py"]


def test_only_refuses_a_new_or_deleted_file_even_with_that_name(repo, tmp_path):
    diff = patch_of(repo, {"docs/AGENTS.md": "x\n"})
    assert judge(repo, tmp_path, diff, only=["docs/AGENTS.md"])["ok"] is False
    (repo / "AGENTS.md").unlink()
    git(repo, "add", "-A")
    diff = git(repo, "diff", "--cached", "--binary").stdout
    git(repo, "reset", "-q", "--hard")
    assert judge(repo, tmp_path, diff, only=["AGENTS.md"])["ok"] is False


def test_only_refuses_a_mode_change(repo, tmp_path):
    (repo / "AGENTS.md").chmod(0o755)
    git(repo, "add", "-A")
    diff = git(repo, "diff", "--cached", "--binary").stdout
    git(repo, "reset", "-q", "--hard")
    (repo / "AGENTS.md").chmod(0o644)
    assert judge(repo, tmp_path, diff, only=["AGENTS.md"])["ok"] is False


def test_max_lines_keeps_a_proposal_small(repo, tmp_path):
    big = "# Rules\n\n" + "".join(f"- rule {i}\n" for i in range(40))
    diff = patch_of(repo, {"AGENTS.md": big})
    result = judge(repo, tmp_path, diff, only=["AGENTS.md"], max_lines=20)
    assert result["ok"] is False and "lines" in result["violations"][0]["reason"]


def test_only_with_apply_applies_the_judged_tree(repo, tmp_path):
    diff = patch_of(repo, {"app/bookings.py": "x: int = 2\n"})
    result = judge(repo, tmp_path, diff, only=["app/bookings.py"], apply=True)
    assert result["ok"] is True
    assert (repo / "app/bookings.py").read_text() == "x: int = 2\n"


def test_only_on_the_command_line(repo, tmp_path):
    diff = patch_of(repo, {"AGENTS.md": "# Rules\n- two\n", "app/bookings.py": "y = 1\n"})
    (tmp_path / "p.patch").write_bytes(diff)
    done = subprocess.run(
        [sys.executable, "-I", str(ROOT / "factory/changed_paths.py"), "--repo", str(repo),
         "--patch", str(tmp_path / "p.patch"), "--only", "AGENTS.md", "--max-lines", "10"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert done.returncode == 1
    assert json.loads(done.stdout)["violations"][0]["path"] == "app/bookings.py"


# --- the factory's own instructions need a person -------------------------------------------------


@pytest.mark.parametrize(
    "path",
    ["AGENTS.md", "CLAUDE.md", "REVIEW.md", ".claude/skills/x/SKILL.md", "factory/prompts/a.md",
     "docs/AGENTS.md"],
)  # fmt: skip
def test_these_are_the_factorys_own_instructions(path):
    assert protected_paths.is_instructions(path)
    assert protected_paths.is_protected(path)


@pytest.mark.parametrize("path", ["app/main.py", "docs/api.md", "factory/typecheck.py"])
def test_these_are_not(path):
    assert not protected_paths.is_instructions(path)


ON = {"merge_without_human_review": {"enabled": True, "task_classes": ["docs"]}}


def green(**overrides):
    facts = {
        "state": "open", "draft": False, "head_sha": "a" * 40, "head_tree": "t" * 40,
        "tier": "low", "behavior_changed": False, "labels": ["class:docs"],
        "checks": {"state": "success", "head": "a" * 40, "tree": "t" * 40},
        "review": {"verdict": "pass", "head": "a" * 40},
        "description": {"state": "success", "head": "a" * 40},
        "code_owner_approved": False, "instructions_changed": False,
    }  # fmt: skip
    facts.update(overrides)
    return facts


def test_low_tier_and_an_allowed_class_may_merge_alone_when_no_instruction_changed():
    # Module 13: the class comes from trusted code and its level from factory/autonomy.yaml.
    import autonomy

    grants = autonomy.loads(
        "version: 1\nclasses:\n  dependency-update:\n    low:\n      level: merge\n"
        '      reason: "Lock-file bumps of packages we already use."\n'
        '      approved_by: alice\n      approved_at: "2026-12-03"\n'
    )
    facts = green(task_class="dependency-update", paths=["uv.lock"],
                  autonomy={"provenance_ok": True, "owners": ["alice"],
                            "demotions": []})  # fmt: skip
    dep_on = {
        "merge_without_human_review": {"enabled": True, "task_classes": ["dependency-update"]}
    }
    assert merge_policy.decide(facts, dep_on, grants)["outcome"] == "merge_without_human_review"


def test_an_instruction_change_never_merges_alone_whatever_the_tier_says():
    result = merge_policy.decide(green(instructions_changed=True), ON)
    assert result["outcome"] == "needs_code_owner"
    assert any("instructions" in r for r in result["reasons"])


def test_an_unknown_answer_is_treated_as_an_instruction_change():
    facts = green()
    del facts["instructions_changed"]
    assert merge_policy.decide(facts, ON)["outcome"] != "merge_without_human_review"


def test_an_instruction_change_with_the_owners_approval_is_ready_for_a_person_to_merge():
    result = merge_policy.decide(green(instructions_changed=True, code_owner_approved=True), ON)
    assert result["outcome"] == "ready_for_human_merge"


def test_policy_facts_says_whether_an_instruction_changed():
    pr = {"state": "OPEN", "headRefOid": "a" * 40, "labels": []}
    for paths, expected in ((["AGENTS.md"], True), (["app/main.py"], False), ([], None)):
        static = {"tier": "low", "behavior_changed": False, "paths": paths}
        facts = policy_facts.assemble(pr, [], [], static, [], "t" * 40)
        assert facts["instructions_changed"] is expected, paths


# --- a maintenance pull request is handed to a person, never reworked -----------------------------


@pytest.mark.parametrize(
    "paths", [["AGENTS.md"], ["app/bookings.py", "factory/strict-exceptions.txt"]]
)
def test_the_rework_loop_hands_a_maintenance_pull_request_to_a_person(tmp_path, paths):
    finding = {"severity": "major", "file": paths[0], "line": 1, "quote": "x"}
    verdict = {"verdict": "fail", "usable": True, "findings": [finding]}
    static = {"paths": paths, "changes": [{"path": p, "status": "M"} for p in paths]}
    (tmp_path / "v.json").write_text(json.dumps(verdict))
    (tmp_path / "s.json").write_text(json.dumps(static))
    (tmp_path / "c.json").write_text("[]")
    rework_guard.main(["next", "--verdict", str(tmp_path / "v.json"), "--static",
                       str(tmp_path / "s.json"), "--commits-json", str(tmp_path / "c.json"),
                       "--out", str(tmp_path / "n.json")])  # fmt: skip
    assert json.loads((tmp_path / "n.json").read_text())["action"] == "needs_human"


def test_a_delivery_pull_request_neither_starts_a_retro_nor_counts():
    deliver = pr(5, [], "deliver/855e3903161b")
    out = retro_gate.decide(deliver, [deliver], last_retro_at=None, open_retros=0, every=1)
    assert out["go"] is False
    merged = [pr(1), deliver, pr(6)]
    out = retro_gate.decide(merged[-1], merged, last_retro_at=None, open_retros=0, every=3)
    assert out["go"] is False and "2 of 3" in out["reason"]


def test_the_pull_request_that_started_the_run_is_always_read():
    merged = [pr(n, merged_at=f"2026-12-03T10:0{n}:00Z") for n in range(1, 6)]
    out = retro_gate.decide(merged[1], merged, last_retro_at=None, open_retros=0, every=1)
    assert out["go"] is True and out["read"] == [2]
    out = retro_gate.decide(merged[1], merged, last_retro_at=None, open_retros=0, every=3)
    assert out["read"] == [2, 4, 5]


# --- retro: the reply and the pull request body ---------------------------------------------------


def test_the_retro_reply_becomes_a_bounded_rationale_and_evidence():
    evidence = ["#33: the reviewer asked for a test of the email twin"] * 9
    text = json.dumps(
        {"changed": True, "rationale": "::warning::x\n" + "r" * 3000, "evidence": evidence}
    )
    out = retro_gate.proposal(text)
    assert out["usable"] is True and out["changed"] is True
    assert len(out["rationale"]) <= retro_gate.MAX_TEXT
    assert not any(x.lstrip().startswith("::") for x in out["rationale"].splitlines())
    assert len(out["evidence"]) == retro_gate.MAX_EVIDENCE


@pytest.mark.parametrize("text", ["", "no json", json.dumps({"changed": "yes"}),
                                  json.dumps({"changed": True, "rationale": ""})])  # fmt: skip
def test_an_unusable_retro_reply_is_said_so(text):
    out = retro_gate.proposal(text)
    assert out["usable"] is False


def test_the_pull_request_body_says_a_person_decides_and_that_merging_starts_nothing():
    # Changed with the security fixes: the body no longer carries the agent's rationale or
    # evidence (test_m12_secfix.py checks that none of it appears); it is fixed words and the
    # numbers that were read.
    out = retro_gate.proposal(
        json.dumps({"changed": True, "rationale": "Say X.", "evidence": ["#3"]})
    )
    body = retro_gate.pr_body(out, read=[3, 4], run_url="https://example.invalid/r/1")
    assert "Say X." not in body and "#3" in body and "https://example.invalid/r/1" in body
    assert "a person" in body and "never merges" in body.lower()
    assert "starts no retro" in body


def test_an_empty_answer_from_gh_means_no_merged_pull_request(tmp_path):
    """Found live: gh api --jq prints an empty line for null, not the word null."""
    (tmp_path / "pr.json").write_text("\n")
    (tmp_path / "merged.json").write_text("[]\n")
    done = subprocess.run(
        [sys.executable, "-I", str(ROOT / "factory/retro_gate.py"), "decide",
         "--pr-json", str(tmp_path / "pr.json"), "--merged-json", str(tmp_path / "merged.json")],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["go"] is False


def test_a_retro_that_proposed_nothing_still_resets_the_count(tmp_path):
    """Found live: a retro that ends with no change opens no pull request. Counting only from
    the last proposal would start a retro on every merge after the Nth, each one a model run."""
    merged = [pr(n, merged_at=f"2026-12-03T10:0{n}:00Z") for n in range(1, 6)]
    out = retro_gate.decide(
        merged[-1], merged, ["2026-12-03T09:00:00Z", "2026-12-03T10:03:30Z"], 0, 3
    )
    assert out["go"] is False and "2 of 3" in out["reason"]
    (tmp_path / "pr.json").write_text(json.dumps(merged[-1]))
    (tmp_path / "merged.json").write_text(json.dumps(merged))
    done = subprocess.run(
        [sys.executable, "-I", str(ROOT / "factory/retro_gate.py"), "decide",
         "--pr-json", str(tmp_path / "pr.json"), "--merged-json", str(tmp_path / "merged.json"),
         "--every", "3", "--last-retro-at", "2026-12-03T09:00:00Z",
         "--last-retro-at", "2026-12-03T10:03:30Z", "--last-retro-at", ""],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["go"] is False


def test_the_retro_gate_reads_its_own_earlier_runs():
    text = (ROOT / ".github" / "workflows" / "retro.yml").read_text()
    assert "actions/workflows/retro.yml/runs" in text
    assert '--last-retro-at "$last_run"' in text
