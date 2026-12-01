"""Checks on .github/workflows/reviewer.yml that a reviewer would otherwise do by eye.

The reviewer reads untrusted text with a model. These tests pin the properties that keep that safe:
the model job holds a read-only token and no write tool, the harness comes from the default branch,
text from the pull request reaches only files and environment variables, and the job that writes is
a small one that runs no agent and no pull-request code.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "reviewer.yml"
TEXT = WORKFLOW.read_text() if WORKFLOW.exists() else ""
JOBS = ["prepare", "policy", "gates", "scenarios", "review", "post", "decide"]

pytestmark = pytest.mark.skipif(not WORKFLOW.exists(), reason="reviewer.yml is not installed")


def job_block(name):
    match = re.search(rf"^  {re.escape(name)}:\n(.*?)(?=^  [a-z]+:\n|\Z)", TEXT, flags=re.M | re.S)
    assert match, f"no job called {name}"
    return match.group(1)


def code(text):
    return "\n".join(ln for ln in text.splitlines() if not ln.strip().startswith("#"))


def test_the_jobs_are_exactly_these():
    assert re.findall(r"^  ([a-z]+):\n", TEXT.split("\njobs:\n", 1)[1], flags=re.M) == JOBS


def test_it_is_started_by_dispatch_only_so_a_pull_request_cannot_start_it_or_change_it():
    on = re.search(r"^on:\n(.*?)(?=^\S)", TEXT, flags=re.M | re.S).group(1)
    assert "workflow_dispatch" in on
    for event in ("pull_request", "pull_request_target", "issue_comment", "push", "issues"):
        assert event not in on


def test_permissions_start_empty_and_nothing_here_writes_code():
    assert re.search(r"^permissions: \{\}", TEXT, flags=re.M)
    assert "contents: write" not in TEXT


def test_inputs_reach_only_environment_variables():
    for number, line in enumerate(TEXT.splitlines(), start=1):
        if "inputs." in line and not line.strip().startswith("#"):
            ok = re.fullmatch(r"\s+(PR|WANT_HEAD|HEAD_SHA): \$\{\{ inputs\.\w+ \}\}", line) or (
                re.fullmatch(r"\s*(group|run-name): .*", line)
            )
            assert ok, f"line {number} uses an input outside env: {line.strip()}"


def test_the_run_name_is_quoted():
    assert re.search(r'^run-name: "', TEXT, flags=re.M)


def test_every_action_is_pinned_to_a_full_commit_sha():
    refs = [a or b for a, b in re.findall(r"^\s+- uses: (\S+)|^\s+uses: (\S+)", TEXT, flags=re.M)]
    assert refs
    for ref in refs:
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", ref), ref


def test_no_run_script_or_prompt_holds_a_pull_request_or_ticket_expression():
    for block in re.findall(r"run: \|\n((?:\s{10,}.*\n)+)", TEXT):
        assert "github.event" not in block and "inputs." not in block
    for block in re.findall(r"prompt: \|\n((?:\s{12,}.*\n)+)", TEXT):
        assert "${{" not in block


def test_there_is_exactly_one_agent_step_and_it_is_in_the_review_job():
    assert len(re.findall(r"uses: anthropics/claude-code-action@", TEXT)) == 1
    assert "claude-code-action" in job_block("review")
    for other in JOBS:
        if other != "review":
            assert "claude-code-action" not in job_block(other)


def test_the_review_job_has_a_read_only_token_and_read_only_tools_and_a_turn_limit():
    body = job_block("review")
    perms = re.search(r"permissions:\n((?:\s{6}\S.*\n)+)", body).group(1)
    assert re.findall(r"(\w+): (\w+)", perms) == [("contents", "read")]
    assert '--tools "Read,Glob,Grep"' in body
    assert "--max-turns" in body
    tools = re.search(r'--tools "([^"]*)"', body).group(1).split(",")
    assert tools == ["Read", "Glob", "Grep"]
    allowed = re.search(r'--allowedTools "([^"]*)"', body).group(1).split(",")
    assert allowed == tools


def test_the_review_job_checks_out_the_default_branch_not_the_pull_request():
    body = job_block("review")
    assert "ref:" not in body
    assert "persist-credentials: false" in body


def test_the_reviewer_prompt_is_a_file_from_the_default_branch():
    assert "factory/prompts/reviewer.md" in job_block("review")


def test_the_review_job_does_not_see_the_evaluator_or_the_scenarios():
    body = code(job_block("review"))
    for word in ("EVALUATOR", "evaluator", "holdout", "environment:"):
        assert word not in body


def test_the_evaluator_token_is_named_once_and_only_in_the_scenarios_job():
    assert len(re.findall(r"secrets\.EVALUATOR_TOKEN", code(TEXT))) == 1
    assert "secrets.EVALUATOR_TOKEN" in job_block("scenarios")
    assert re.findall(r"^    environment: (\w+)", TEXT, flags=re.M) == ["evaluator"]
    assert "environment: evaluator" in job_block("scenarios")


def test_the_candidate_is_prepared_before_the_token_step_and_scenarios_run_after():
    body = job_block("scenarios")
    order = [
        body.index("bind.py apply"),
        body.index("uv sync"),
        body.index("EVALUATOR_TOKEN"),
        body.index("runner.py"),
    ]
    assert order == sorted(order)


def test_every_checkout_discards_its_credentials():
    for job in JOBS:
        body = job_block(job)
        assert body.count("actions/checkout@") == body.count("persist-credentials: false")


def test_the_jobs_that_run_the_pull_requests_files_hold_read_only_tokens_and_no_secret():
    for job in ("policy", "gates", "scenarios"):
        body = code(job_block(job))
        perms = re.search(r"permissions:\n((?:\s{6}\S.*\n)+)", job_block(job)).group(1)
        assert re.findall(r"(\w+): (\w+)", perms) == [("contents", "read")]
        assert "GH_TOKEN" not in body and "secrets.GITHUB_TOKEN" not in body


def test_the_gates_job_runs_the_default_branchs_script_on_the_candidate_checkout():
    body = job_block("gates")
    assert "path: candidate" in body and "path: trusted" in body
    assert "python3 -I trusted/factory/run_gates.py" in body


def test_post_and_decide_run_no_agent_and_no_pull_request_code():
    for job in ("post", "decide"):
        body = code(job_block(job))
        assert (
            "claude-code-action" not in body and "uv sync" not in body and "candidate" not in body
        )
        assert "pytest" not in body


def test_only_post_and_decide_may_write_and_post_cannot_dispatch():
    assert "actions: write" not in job_block("post")
    for job in ("prepare", "policy", "gates", "scenarios", "review"):
        for word in ("write", "pull-requests: write", "statuses: write"):
            perms = re.search(r"permissions:\n((?:\s{6}\S.*\n)+)", job_block(job)).group(1)
            assert word not in perms.replace("contents", "")


def test_a_verdict_is_computed_by_code_from_the_reply_file():
    body = job_block("post")
    assert "factory/verdict.py finalize" in body
    assert "review-raw" in body


def test_a_stale_head_is_checked_before_a_verdict_is_posted():
    body = job_block("post")
    assert body.index("headRefOid") < body.index("$py review")


def test_the_policy_reads_its_setting_and_owners_from_the_default_branch_checkout():
    body = job_block("decide")
    assert "actions/checkout@" in body and "ref:" not in body
    assert "policy_facts.py collect" in body and "merge_policy.py decide" in body
    assert "--codeowners .github/CODEOWNERS" in body


def test_decide_hands_over_to_rework_only_through_the_guard():
    body = job_block("decide")
    assert body.index("rework_guard.py next") < body.index("gh workflow run rework.yml")


def test_nothing_in_the_workflow_prints_the_token():
    for line in code(TEXT).splitlines():
        if "EVALUATOR_TOKEN" in line or "CLAUDE_CODE_OAUTH_TOKEN" in line:
            assert "echo" not in line and "printf" not in line


def test_the_private_scenario_result_is_never_uploaded():
    assert "private-result" not in code(TEXT)


def test_decide_runs_even_though_an_ancestor_job_was_skipped():
    # Found live: `scenarios` is skipped for a docs-only change, and GitHub then skipped `decide`
    # too, because the implicit success() looks at every ancestor, not only the direct needs.
    body = job_block("decide")
    cond = re.search(r"^    if: (.*)$", body, flags=re.M).group(1)
    assert "always()" in cond and "needs.post.result == 'success'" in cond
    assert "needs.post.outputs.stale == 'false'" in cond


def test_the_agent_step_allows_the_actions_bot_and_no_other_bot():
    # Found live: a reviewer run dispatched by the rework workflow has the actor github-actions,
    # a bot, and the action refuses it unless that bot is listed. Only that one bot, never "*".
    body = job_block("review")
    assert re.findall(r'allowed_bots: "([^"]*)"', body) == ["github-actions"]
