"""Checks on .github/workflows/implementer.yml that a reviewer would otherwise do by eye.

The learner's repository has no YAML library, so these read the file as text. They are a guard
against the three edits that quietly weaken the workflow: an issue field pasted into a command,
an action left on a tag, and a fourth agent step.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "implementer.yml"
TEXT = WORKFLOW.read_text() if WORKFLOW.exists() else ""

import pytest  # noqa: E402

pytestmark = pytest.mark.skipif(not WORKFLOW.exists(), reason="implementer.yml is not installed")


def test_ticket_text_only_enters_through_env():
    for number, line in enumerate(TEXT.splitlines(), start=1):
        if re.search(r"github\.event\.issue\.(title|body)", line):
            ok = re.fullmatch(
                r"\s+ISSUE_(TITLE|BODY): \$\{\{ github\.event\.issue\.(title|body) \}\}", line
            )
            assert ok, f"line {number} puts ticket text somewhere other than env: {line.strip()}"


def test_no_expression_inside_a_prompt_comes_from_the_ticket():
    for block in re.findall(r"prompt: \|\n((?:\s{12,}.*\n)+)", TEXT):
        assert "${{" not in block


def test_every_third_party_action_is_pinned_to_a_full_commit_sha():
    uses = re.findall(r"^\s+- uses: (\S+)|^\s+uses: (\S+)", TEXT, flags=re.M)
    refs = [a or b for a, b in uses]
    assert refs, "no actions found"
    for ref in refs:
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", ref), f"not pinned to a commit: {ref}"


def test_there_are_exactly_three_agent_steps_two_of_them_repairs():
    # Module 9: each agent step is a call of the sandbox wrapper, not the agent action.
    assert len(re.findall(r"sandbox/sandbox\.sh\" agent ", TEXT)) == 3
    assert "claude-code-action" not in TEXT
    assert "Agent, repair round 1 of 2" in TEXT
    assert "Agent, repair round 2 of 2" in TEXT
    assert "round 3" not in TEXT.replace("no round 3", "").lower()


def test_the_agent_gets_an_explicit_permission_mode_and_tool_list_and_a_turn_limit():
    # Module 9: the wrapper sets the permission mode; the workflow passes the list and the limits.
    assert TEXT.count('--tools "$AGENT_TOOLS"') == 3
    assert TEXT.count('--max-turns "$MAX_TURNS"') == 3
    assert TEXT.count('--timeout "$AGENT_TIMEOUT"') == 3
    wrapper = (ROOT / "sandbox" / "sandbox.sh").read_text()
    assert "--permission-mode acceptEdits" in wrapper and "--allowedTools" in wrapper
    assert "Bash(uv run pytest:*)" in TEXT
    assert "Bash(*)" not in TEXT and 'Bash"' not in TEXT


def test_permissions_start_empty_and_only_publish_may_write_code():
    assert re.search(r"^permissions: \{\}", TEXT, flags=re.M)
    jobs = re.split(r"^  (?=[a-z]+:\n)", TEXT, flags=re.M)
    writers = [j.split(":", 1)[0] for j in jobs if "contents: write" in j]
    assert writers == ["publish"]


def test_the_run_name_is_quoted():
    assert re.search(r'^run-name: ".*#.*"', TEXT, flags=re.M)


def test_the_build_label_is_the_only_trigger_and_other_labels_do_not_share_its_group():
    assert "types: [labeled]" in TEXT
    assert "factory-ignored-" in TEXT


# --- the attempt is saved when the run escalates ----------------------------------------------


def step_block(name):
    """The text of the step called `name`, up to the next step."""
    match = re.search(
        rf"^      - name: {re.escape(name)}\n(.*?)(?=^      - |^  [a-z]+:\n|\Z)",
        TEXT,
        flags=re.M | re.S,
    )
    assert match, f"no step called {name}"
    return match.group(1)


def test_the_attempt_is_saved_only_when_the_run_escalates():
    block = step_block("Save the attempt")
    assert "gates_failed" in block and "path_violation" in block
    assert "attempt.patch" in block
    assert "git push" not in block and "git apply" not in block and "git commit" not in block


def test_the_attempt_is_in_the_uploaded_artifact_and_never_applied():
    assert "attempt.patch" in TEXT
    publish = TEXT[TEXT.index("\n  publish:") : TEXT.index("\n  report:")]
    assert "attempt.patch" not in publish


def save_the_attempt(tmp_path, change, outcome="gates_failed"):
    """Run the workflow's own step on a checkout, the way the build job leaves one."""
    import os
    import subprocess

    run = step_block("Save the attempt").split("run: |\n", 1)[1]
    lines = [ln for ln in run.splitlines() if ln.startswith(" " * 10)]  # not the next comment
    script = "\n".join(line[10:] for line in lines)
    repo, temp = tmp_path / "candidate", tmp_path / "temp"
    (repo / "app").mkdir(parents=True)
    (temp / "run/agent-0").mkdir(parents=True)
    (temp / "run/agent-0/agent.patch").write_text("the refused patch\n")

    def sh(cmd, cwd=repo, **extra):
        env = {**os.environ, "RUNNER_TEMP": str(temp), **extra}
        return subprocess.run(["bash", "-ec", cmd], cwd=cwd, env=env, capture_output=True,
                              text=True, check=True)  # fmt: skip

    sh("git init -q -b main && git config user.email t@e && git config user.name t")
    (repo / ".gitignore").write_text("*.db\n")
    (repo / "app" / "main.py").write_text("x = 1\n")
    sh("git add -A && git commit -q -m base")
    sh(f"git clone -q {repo} {tmp_path / 'base'}", cwd=tmp_path)
    change(repo)
    tree = sh("git add -A && git write-tree").stdout.strip()
    before = sh("git status --porcelain").stdout
    sh(script, cwd=tmp_path, TREE=tree, ROUND="0", OUTCOME=outcome)
    assert sh("git status --porcelain").stdout == before  # the checkout is as it was
    return temp / "run" / "attempt.patch", lambda cmd: sh(cmd, cwd=tmp_path / "base")


def test_the_save_commands_capture_new_changed_and_binary_files_and_leave_the_tree_alone(tmp_path):
    def change(repo):
        (repo / "app" / "main.py").write_text("x = 2\n")
        (repo / "app" / "new.py").write_text("y = 1\n")
        (repo / "app" / "blob.bin").write_bytes(bytes(range(256)))
        (repo / "scratch.db").write_text("ignored")

    patch, in_base = save_the_attempt(tmp_path, change)
    text = patch.read_bytes()
    assert b"app/new.py" in text and b"app/main.py" in text and b"app/blob.bin" in text
    assert b"scratch.db" not in text
    in_base(f"git apply --check {patch}")  # it applies to a clean copy


def test_a_clean_tree_gives_an_empty_patch_not_an_error(tmp_path):
    patch, _ = save_the_attempt(tmp_path, lambda repo: None)
    assert patch.read_bytes() == b""


def test_after_a_path_violation_the_refused_patch_is_what_is_saved(tmp_path):
    patch, _ = save_the_attempt(tmp_path, lambda repo: None, "path_violation")
    assert patch.read_text() == "the refused patch\n"


# =================================================================================================
# Module 7: the holdout gate
# =================================================================================================


def job_block(name):
    """The text of one job: from `  name:` to the next job or the end."""
    match = re.search(rf"^  {re.escape(name)}:\n(.*?)(?=^  [a-z]+:\n|\Z)", TEXT, flags=re.M | re.S)
    assert match, f"no job called {name}"
    return match.group(1)


def code_lines(text):
    """Lines that are not comments: what the runner reads."""
    return [ln for ln in text.splitlines() if not ln.strip().startswith("#")]


def steps_of(job):
    """The steps of a job as a list of text blocks, in file order."""
    body = job_block(job)
    parts = re.split(r"^      - ", body, flags=re.M)
    return ["      - " + p for p in parts[1:]]


def test_there_is_an_evaluate_job_and_it_is_the_only_job_with_an_environment():
    assert "\n  evaluate:\n" in TEXT
    envs = [
        j
        for j in re.findall(r"^  ([a-z]+):\n", TEXT, flags=re.M)
        if re.search(r"^    environment:", job_block(j), flags=re.M)
    ]
    assert envs == ["evaluate"]
    assert re.search(r"^    environment: evaluator\s*$", job_block("evaluate"), flags=re.M)


def test_the_evaluator_token_is_named_once_outside_comments_and_only_in_the_evaluate_job():
    named = [ln for ln in code_lines(TEXT) if "EVALUATOR_TOKEN" in ln]
    assert len(named) == 1, named
    assert "EVALUATOR_TOKEN" in "\n".join(code_lines(job_block("evaluate")))
    for other in ("authorise", "guard", "prefilter", "build", "publish", "report"):
        assert "EVALUATOR" not in "\n".join(code_lines(job_block(other))).replace(
            "evaluate.", ""
        ).replace("needs.evaluate", "")


def test_the_token_goes_only_to_a_checkout_of_the_evaluator_repository_that_keeps_no_credentials():
    steps = [s for s in steps_of("evaluate") if "EVALUATOR_TOKEN" in s]
    assert len(steps) == 1
    step = steps[0]
    assert "uses: actions/checkout@" in step
    assert re.search(r"token: \$\{\{ secrets\.EVALUATOR_TOKEN \}\}", step)
    assert "persist-credentials: false" in step
    assert "vars.EVALUATOR_REPO" in step  # the repository name is configuration, not in the file
    assert "path: evaluator" in step


def test_the_token_step_is_not_a_step_that_runs_candidate_code():
    step = [s for s in steps_of("evaluate") if "EVALUATOR_TOKEN" in s][0]
    assert "run:" not in step


def test_no_step_that_runs_a_command_in_the_evaluate_job_has_a_secret_in_its_environment():
    for step in steps_of("evaluate"):
        if "run:" in step:
            assert "secrets." not in step, step.splitlines()[0]
            assert "github.token" not in step and "GH_TOKEN" not in step


def test_every_checkout_in_the_evaluate_job_discards_its_credentials():
    checkouts = [s for s in steps_of("evaluate") if "actions/checkout@" in s]
    assert len(checkouts) == 3  # trusted, candidate, evaluator
    for step in checkouts:
        assert "persist-credentials: false" in step


def test_the_candidate_is_prepared_before_the_evaluator_is_fetched_and_scenarios_run_after():
    names = [
        re.search(r"name: (.+)", s).group(1) if "name:" in s else s.splitlines()[0]
        for s in steps_of("evaluate")
    ]
    body = job_block("evaluate")
    i_apply = body.index("bind.py apply")
    i_install = body.index("uv sync")
    i_token = body.index("EVALUATOR_TOKEN")
    i_run = body.index("runner.py")
    assert i_apply < i_token and i_install < i_token < i_run, names


def test_the_evaluate_job_may_only_read_contents_and_runs_no_agent():
    body = job_block("evaluate")
    assert re.search(r"^    permissions:\n      contents: read\n(?!      )", body, flags=re.M)
    assert "claude-code-action" not in body
    assert "write" not in "\n".join(code_lines(body)).replace("write-tree", "")


def test_evaluate_runs_after_build_only_for_a_change_that_passed_the_gates():
    body = job_block("evaluate")
    assert re.search(r"needs: \[authorise, build\]", body)
    assert "needs.build.outputs.outcome == 'pr_ready'" in body


def test_the_scenarios_run_in_a_step_of_their_own_that_cannot_stop_the_job_before_the_decision():
    runner = [s for s in steps_of("evaluate") if "runner.py" in s]
    assert len(runner) == 1
    assert "continue-on-error: true" in runner[0]
    assert "--evaluator-commit" in runner[0]


def test_only_the_public_result_is_uploaded_never_the_private_one():
    uploads = [s for s in steps_of("evaluate") if "upload-artifact@" in s]
    assert len(uploads) == 1
    path_block = uploads[0].split("path:", 1)[1]
    assert "holdout.json" in path_block and "binding.json" in path_block
    assert "private-result" not in path_block
    assert not re.search(r"path:\s*\.holdout\s*$", uploads[0], flags=re.M)  # not the whole folder


def test_publish_needs_the_gate_and_only_starts_when_it_passed():
    body = job_block("publish")
    assert re.search(r"needs: \[authorise, build, evaluate\]", body)
    assert "needs.evaluate.outputs.verdict == 'pass'" in body
    assert "needs.build.outputs.outcome == 'pr_ready'" in body


def test_publish_checks_that_the_commit_is_the_change_that_was_evaluated_before_it_pushes():
    body = job_block("publish")
    assert "bind.py verify-published" in body
    assert body.index("bind.py verify-published") < body.index("git -C candidate push")
    assert "head_tree" in body  # the commit's tree is written to the evidence


def test_publish_downloads_outside_the_checkouts_so_the_path_check_sees_only_the_patch():
    # Module 9: the checkouts are in candidate/ and trusted/, and the artifacts are next to them.
    # A file downloaded into the candidate would be in the way of the path check.
    body = job_block("publish")
    pattern = r"uses: actions/download-artifact@.*?\n\s+with:\n(?:\s+.*\n)*?\s+path: (\S+)"
    paths = re.findall(pattern, body)
    assert len(paths) == 2, paths
    for path in paths:
        assert path == ".factory-run" or path.startswith(".factory-run/"), path
    assert ".holdout-in" not in body


def test_a_holdout_failure_is_reported_on_the_ticket_and_escalates_without_a_repair_round():
    body = job_block("report")
    assert "holdout_failed" in body and "gate_unavailable" in body
    assert "needs.evaluate" in body
    assert "holdout_feedback.py" in job_block("evaluate")  # the words are made where the result is
    # still exactly three agent steps: the gate adds no loop
    assert len(re.findall(r"sandbox/sandbox\.sh\" agent ", TEXT)) == 3


def test_the_report_job_does_not_read_the_private_result():
    assert "private-result" not in "\n".join(code_lines(job_block("report")))


def test_the_build_job_cannot_see_the_gate():
    body = "\n".join(code_lines(job_block("build")))
    for word in ("EVALUATOR", "evaluator", "holdout", "scenario"):
        assert word not in body, word
    assert "environment:" not in body


def test_the_workflow_never_prints_or_echoes_the_token():
    for line in code_lines(TEXT):
        if "EVALUATOR_TOKEN" in line:
            assert "echo" not in line and "printf" not in line


# =================================================================================================
# Module 8: the work-in-progress limit and the hand-over to the reviewer
# =================================================================================================


def test_there_is_a_wip_job_between_the_tripwire_and_the_build():
    body = job_block("wip")
    assert "needs: prefilter" in body
    assert "needs.prefilter.outputs.refused == 'false'" in body
    build = job_block("build")
    assert re.search(r"needs: \[authorise, prefilter, wip\]", build)
    assert "needs.wip.outputs.blocked == 'false'" in build


def test_the_wip_job_reads_the_limit_from_a_variable_and_fails_closed():
    body = job_block("wip")
    assert "vars.FACTORY_WIP_LIMIT" in body
    assert "queue_stats.py wip" in body
    assert re.search(r'\[ "\$rc" -gt 1 \]', body)  # an error is not "under the limit"


def test_the_wip_job_is_read_only_and_runs_no_agent():
    body = job_block("wip")
    assert re.search(r"permissions:\n\s+contents: read\n\s+pull-requests: read\n", body)
    assert "claude-code-action" not in body and "environment:" not in body


def test_the_report_says_when_the_queue_was_full_and_before_it_blames_the_build():
    body = job_block("report")
    assert "needs.wip" in body
    assert body.index("wip_limit") < body.index('"$BUILD_RESULT" = "cancelled"')


def test_a_full_queue_is_not_handed_to_a_person_it_is_a_wait():
    body = job_block("report")
    start = body.index('elif [ "$WIP_BLOCKED" = "true" ]')
    branch = body[start : start + 200]
    assert "needs-human" not in branch


def test_publish_reports_the_commit_it_pushed():
    body = job_block("publish")
    assert "head_sha: ${{" in body
    commit = r"head=\$\(git -C candidate rev-parse HEAD\)\n\s+echo \"head_sha=\$head\" >> "
    assert re.search(commit, body)


def test_the_review_job_only_dispatches_the_reviewer_and_holds_one_permission():
    body = job_block("review")
    assert "needs: publish" in body
    assert "needs.publish.result == 'success'" in body
    assert "gh workflow run reviewer.yml" in body
    assert re.search(r"permissions:\n\s+actions: write(?: #.*)?\n", body)
    for word in ("contents:", "claude-code-action", "environment:", "checkout"):
        assert word not in code_lines_text(body)


def code_lines_text(text):
    return "\n".join(code_lines(text))


def test_the_review_job_takes_the_pull_request_number_from_the_url_publish_returned():
    body = job_block("review")
    assert "PR_URL: ${{ needs.publish.outputs.pr_url }}" in body
    assert "${PR_URL##*/}" in body


def test_the_implementer_still_has_exactly_three_agent_steps():
    assert len(re.findall(r"sandbox/sandbox\.sh\" agent ", TEXT)) == 3
