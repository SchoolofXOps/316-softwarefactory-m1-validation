"""Checks on .github/workflows/rework.yml.

A rework round fixes what the review named and nothing else, and every gate that guarded the first
push guards this one: the standing checks and the holdout scenarios run again on the reworked patch
before anything is pushed, by the same job shape as the implementer's.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "rework.yml"
TEXT = WORKFLOW.read_text() if WORKFLOW.exists() else ""
JOBS = ["prepare", "build", "evaluate", "publish", "again", "report"]

pytestmark = pytest.mark.skipif(not WORKFLOW.exists(), reason="rework.yml is not installed")


def job_block(name):
    match = re.search(rf"^  {re.escape(name)}:\n(.*?)(?=^  [a-z]+:\n|\Z)", TEXT, flags=re.M | re.S)
    assert match, f"no job called {name}"
    return match.group(1)


def code(text):
    return "\n".join(ln for ln in text.splitlines() if not ln.strip().startswith("#"))


def perms(job):
    block = re.search(r"permissions:\n((?:\s{6}\S.*\n)+)", job_block(job))
    return dict(re.findall(r"(\S+): (\w+)", block.group(1))) if block else {}


def test_the_jobs_are_exactly_these():
    assert re.findall(r"^  ([a-z]+):\n", TEXT.split("\njobs:\n", 1)[1], flags=re.M) == JOBS


def test_started_by_dispatch_only_and_permissions_start_empty():
    on = re.search(r"^on:\n(.*?)(?=^\S)", TEXT, flags=re.M | re.S).group(1)
    assert "workflow_dispatch" in on and "pull_request" not in on and "issue_comment" not in on
    assert re.search(r"^permissions: \{\}", TEXT, flags=re.M)


def test_inputs_reach_only_environment_variables():
    for number, line in enumerate(TEXT.splitlines(), start=1):
        if "inputs." in line and not line.strip().startswith("#"):
            ok = (
                re.fullmatch(r"\s+(PR|HEAD_SHA|REVIEW_RUN): \$\{\{ inputs\.\w+ \}\}", line)
                or re.fullmatch(r"\s*(group|run-name): .*", line)
                # an action input, only after `prepare` has checked it is a full commit id
                or re.fullmatch(r"\s+ref: \$\{\{ inputs\.head_sha \}\}", line)
            )
            assert ok, f"line {number}: {line.strip()}"


def test_every_action_is_pinned_to_a_full_commit_sha():
    refs = [a or b for a, b in re.findall(r"^\s+- uses: (\S+)|^\s+uses: (\S+)", TEXT, flags=re.M)]
    for ref in refs:
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", ref), ref


def test_exactly_one_agent_step_one_attempt_no_repair_loop():
    # Module 9: the agent step is a call of the sandbox wrapper, not the agent action.
    assert len(re.findall(r"sandbox/sandbox\.sh\" agent ", TEXT)) == 1
    assert "sandbox/sandbox.sh\" agent " in job_block("build")
    assert "claude-code-action" not in TEXT
    assert "--resume" not in TEXT


def test_the_agent_gets_an_explicit_tool_list_a_permission_mode_and_a_turn_limit():
    body = job_block("build")
    # The wrapper sets the permission mode. The workflow passes the list and the limits.
    wrapper = (ROOT / "sandbox" / "sandbox.sh").read_text()
    assert "--permission-mode acceptEdits" in wrapper and "--allowedTools" in wrapper
    assert '--max-turns "$MAX_TURNS" --timeout "$AGENT_TIMEOUT" --tools "$AGENT_TOOLS"' in body
    assert 'AGENT_TOOLS: "Read,Edit,Write,Glob,Grep,Bash(uv run pytest:*)' in body
    assert "Bash(*)" not in body


def test_the_build_job_is_read_only_and_cannot_see_the_gate():
    assert perms("build") == {"contents": "read"}
    body = code(job_block("build"))
    for word in ("EVALUATOR", "evaluator", "holdout", "scenario", "environment:"):
        assert word not in body


def test_only_publish_writes_code_and_only_evaluate_has_the_environment():
    assert re.findall(
        r"^  ([a-z]+):\n(?:(?!^  [a-z]+:\n).)*?contents: write", TEXT, flags=re.M | re.S
    ) == ["publish"]
    assert re.findall(r"^    environment: (\w+)", TEXT, flags=re.M) == ["evaluator"]
    assert "environment: evaluator" in job_block("evaluate")


def test_the_evaluator_token_is_named_once_and_only_in_evaluate():
    assert len(re.findall(r"secrets\.EVALUATOR_TOKEN", code(TEXT))) == 1
    assert "secrets.EVALUATOR_TOKEN" in job_block("evaluate")


def test_publish_needs_the_standing_gates_and_the_holdout_gate_to_have_passed():
    body = job_block("publish")
    assert "needs: [prepare, build, evaluate]" in body
    assert "needs.build.outputs.outcome == 'pr_ready'" in body
    assert "needs.evaluate.outputs.verdict == 'pass'" in body


def test_the_build_job_checks_the_files_changed_against_the_findings_and_runs_the_gates():
    body = job_block("build")
    assert 'rework_guard.py" check' in body
    assert "run_gates.py" in body and "changed_paths.py" in body
    assert body.index("changed_paths.py") < body.index('rework_guard.py" check')
    assert body.index('rework_guard.py" check') < body.index("run_gates.py")


def test_prepare_refuses_unless_the_guard_says_rework_and_the_review_is_for_this_head():
    body = job_block("prepare")
    assert "rework_guard.py next" in body
    assert "reviewer.yml" in body
    assert "head_sha" in body


def test_the_evaluate_job_applies_the_whole_change_to_the_merge_base_and_binds_it():
    body = job_block("evaluate")
    assert "bind.py apply" in body and "base_sha" in body
    order = [
        body.index("bind.py apply"),
        body.index("uv sync"),
        body.index("EVALUATOR_TOKEN"),
        body.index("runner.py"),
    ]
    assert order == sorted(order)


def test_publish_checks_the_tree_before_it_pushes_and_never_forces():
    body = job_block("publish")
    assert body.index("bind.py verify-published") < body.index("git -C candidate push")
    assert "--force" not in body and "-f origin" not in body
    assert "Factory-Rework-Round" in body


def test_the_again_job_dispatches_the_reviewer_for_the_new_head_and_nothing_else():
    body = job_block("again")
    assert "gh workflow run reviewer.yml" in body
    assert perms("again") == {"actions": "write"}


def test_every_checkout_discards_its_credentials():
    for job in JOBS:
        body = job_block(job)
        assert body.count("actions/checkout@") == body.count("persist-credentials: false")


def test_no_step_that_runs_a_command_in_evaluate_has_a_secret_in_its_environment():
    for step in re.split(r"^      - ", job_block("evaluate"), flags=re.M)[1:]:
        if "uses:" in step.split("\n", 2)[0] + step.split("\n", 2)[1]:
            continue
        assert "secrets." not in step


def test_the_workflow_never_prints_a_token():
    for line in code(TEXT).splitlines():
        if "TOKEN" in line:
            assert "echo" not in line and "printf" not in line


def test_the_two_checkouts_are_separate_and_the_agent_never_shares_a_folder_with_the_scripts():
    # Before Module 9, the pull request was at the workspace root and `trusted/` was inside it, so
    # the agent could edit the scripts that judged it. Now each has its own folder, and the
    # scripts are copied outside the workspace before the agent starts.
    body = job_block("build")
    assert "path: trusted" in body and "path: candidate" in body
    assert ".git/info/exclude" not in body
    copy = body.index('archive HEAD factory sandbox')
    assert copy < body.index('sandbox/sandbox.sh" agent ')
    assert "--workdir candidate" in body
