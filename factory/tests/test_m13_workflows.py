"""Module 13: dependency-update.yml and autonomy.yml, checked the way a reviewer would by eye.

- no model and no secret anywhere in either file; every write uses the job's own GITHUB_TOKEN;
- the job that runs `uv lock` and the job that runs the candidate's code hold no write
  permission; the jobs that write run no pull-request code;
- the merge happens only on the policy's fourth outcome, and only for the commit that was checked;
- the image the gates run in is built only after the change was recognised;
- nothing here dispatches another workflow, and the factory can propose a promotion but never
  approve or merge one;
- the time-bound values are variables whose default is the real value.
"""

import os
import re
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "factory"))
import permissions_check  # noqa: E402

DIR = Path(os.environ.get("FACTORY_WORKFLOWS_DIR", ROOT / ".github" / "workflows"))
NAMES = ("dependency-update.yml", "autonomy.yml")
pytestmark = pytest.mark.skipif(
    not all((DIR / n).exists() for n in NAMES), reason="workflows are not installed"
)
WRITES = {"write"}


def load(name):
    document = yaml.safe_load((DIR / name).read_text())
    document["on"] = document.pop(True, document.get("on"))
    return document


def jobs(name):
    return load(name)["jobs"]


def text(name):
    return (DIR / name).read_text()


def steps(job):
    return job.get("steps") or []


def runs(job):
    return "\n".join(s.get("run", "") for s in steps(job))


def writes(job):
    return {k for k, v in (job.get("permissions") or {}).items() if v == "write"}


# --- triggers ------------------------------------------------------------------------------------


def test_dependency_update_runs_only_when_started_by_hand_or_by_a_script():
    on = load("dependency-update.yml")["on"]
    assert set(on) == {"workflow_dispatch"}
    assert set(on["workflow_dispatch"]["inputs"]) == {"package", "version", "pr"}


def test_autonomy_runs_after_a_push_to_main_or_by_hand():
    on = load("autonomy.yml")["on"]
    assert set(on) == {"push", "workflow_dispatch"}
    assert on["push"]["branches"] == ["main"]
    assert set(on["workflow_dispatch"]["inputs"]) >= {"action", "class", "tier", "level", "reason",
                                                      "issue"}  # fmt: skip


@pytest.mark.parametrize("name", NAMES)
def test_one_run_at_a_time(name):
    assert load(name)["concurrency"]["cancel-in-progress"] is False


# --- no model, no secret, no chain ---------------------------------------------------------------


@pytest.mark.parametrize("name", NAMES)
def test_no_model_and_no_secret(name):
    body = text(name)
    assert "claude-code-action" not in body and "sandbox.sh agent" not in body
    assert re.findall(r"secrets\.\w+", body) == []


@pytest.mark.parametrize("name", NAMES)
def test_nothing_dispatches_another_workflow(name):
    for job_id, job in jobs(name).items():
        assert "gh workflow run" not in runs(job), job_id
        assert (job.get("permissions") or {}).get("actions") != "write", job_id


@pytest.mark.parametrize("name", NAMES)
def test_every_checkout_drops_its_credentials(name):
    for job_id, job in jobs(name).items():
        for step in steps(job):
            if str(step.get("uses", "")).startswith("actions/checkout@"):
                assert step["with"]["persist-credentials"] is False, job_id


@pytest.mark.parametrize("name", NAMES)
def test_every_python_call_is_isolated(name):
    for line in text(name).splitlines():
        if re.search(r"\bpython3\s", line) and "python3 -I" not in line:
            pytest.fail(line)


# --- dependency-update: who holds what ----------------------------------------------------------


def test_the_job_that_runs_uv_lock_cannot_write():
    make = jobs("dependency-update.yml")["make"]
    assert "dep_update.py make" in runs(make)
    assert writes(make) == set()


def test_the_job_that_runs_the_candidates_code_cannot_write():
    check = jobs("dependency-update.yml")["check"]
    assert "run_gates.py" in runs(check) and "docker build" in runs(check)
    assert writes(check) == set()


@pytest.mark.parametrize("job_id", ["open", "decide"])
def test_the_jobs_that_write_run_no_pull_request_code(job_id):
    job = jobs("dependency-update.yml")[job_id]
    assert writes(job)
    body = runs(job)
    for forbidden in ("run_gates.py", "docker build", "uv sync", "uv lock", "pytest"):
        assert forbidden not in body, (job_id, forbidden)
    for step in steps(job):
        if str(step.get("uses", "")).startswith("actions/checkout@"):
            assert "ref" not in (step.get("with") or {}), job_id


def test_open_rechecks_the_change_before_it_pushes():
    body = runs(jobs("dependency-update.yml")["open"])
    assert body.index("dep_update.py classify") < body.index("git -C work push")
    assert not re.search(r"git [^\n]*push[^\n]*(--force|\s-f\b)", body)


def test_the_gate_image_is_built_only_after_the_change_was_recognised():
    check = jobs("dependency-update.yml")["check"]
    build = [s for s in steps(check) if "docker build" in s.get("run", "")]
    assert build and all("recognised == 'true'" in str(s.get("if")) for s in build)
    body = runs(check)
    assert body.index("dep_update.py classify") < body.index("docker build")


def test_the_gates_run_in_the_container_with_no_network():
    body = runs(jobs("dependency-update.yml")["check"])
    assert "--sandbox trusted/sandbox/sandbox.sh" in body


def test_the_merge_happens_only_on_the_fourth_outcome_and_only_for_the_checked_commit():
    decide = jobs("dependency-update.yml")["decide"]
    merge = [s for s in steps(decide) if "gh pr merge" in s.get("run", "")]
    assert len(merge) == 1
    assert "merge_without_human_review" in str(merge[0].get("if"))
    assert "--match-head-commit" in merge[0]["run"]
    assert "--admin" not in merge[0]["run"] and "--auto" not in merge[0]["run"]


def test_the_policy_reads_the_default_branchs_autonomy_file_with_live_facts():
    body = runs(jobs("dependency-update.yml")["decide"])
    assert "autonomy_events.py collect" in body
    assert "merge_policy.py decide" in body
    assert body.index("autonomy_events.py collect") < body.index("merge_policy.py decide")


def test_a_merge_is_recorded_and_sampled():
    body = runs(jobs("dependency-update.yml")["decide"])
    assert body.index("gh pr merge") < body.index("autonomy_events.py record-merge")
    assert body.index("record-merge") < body.index("autonomy_events.py sample")


# --- autonomy.yml ---------------------------------------------------------------------------------


def test_demotion_needs_no_person_and_cannot_change_the_code():
    demote = jobs("autonomy.yml")["demote"]
    assert "autonomy_events.py demote" in runs(demote)
    assert "autonomy_events.py incident" in runs(demote)
    assert writes(demote) <= {"statuses", "pull-requests"}
    assert "contents" not in writes(demote)


def test_the_factory_can_propose_a_promotion_but_never_approve_or_merge_it():
    body = text("autonomy.yml")
    assert "gh pr merge" not in body and "gh pr review" not in body
    propose = jobs("autonomy.yml")["propose"]
    assert "autonomy.py promote" in runs(propose) and "gh pr create" in runs(propose)
    assert "--draft" not in runs(propose)


def test_a_promotion_names_the_person_who_asked_for_it_as_the_approver():
    propose = jobs("autonomy.yml")["propose"]
    assert '--by "$ACTOR"' in runs(propose)
    env = {k: v for s in steps(propose) for k, v in (s.get("env") or {}).items()}
    env.update(propose.get("env") or {})
    assert env.get("ACTOR") == "${{ github.actor }}"


# --- parameters and review ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "name,variable,default",
    [
        ("dependency-update.yml", "FACTORY_AUDIT_EVERY", "5"),
        ("autonomy.yml", "FACTORY_DEMOTION_WINDOW", "7d"),
    ],
)
def test_every_time_bound_value_is_a_variable_with_the_real_value_as_default(
    name, variable, default
):
    assert f"${{{{ vars.{variable} || '{default}' }}}}" in text(name)


def test_every_job_that_writes_is_a_reviewed_entry():
    allow = permissions_check.load_allowlist_text(
        (ROOT / "factory" / "permissions-allowlist.json").read_text()
    )
    reviewed = {(e["workflow"], e["job"]) for e in allow["jobs"]}
    for name in NAMES:
        for job_id, job in jobs(name).items():
            if writes(job):
                assert (name, job_id) in reviewed, (name, job_id)


def test_dependency_pull_requests_are_marked_so_the_retro_neither_runs_for_nor_counts_them():
    body = runs(jobs("dependency-update.yml")["open"])
    assert "--label factory:no-chain" in body


def test_the_promotion_body_names_the_asker_without_an_at_mention():
    # Found live (PR #116): "@login" in a body written by a workflow notifies that person again.
    assert "@$ACTOR" not in runs(jobs("autonomy.yml")["propose"])


# --- security review fixes ------------------------------------------------------------------------

GUARD = "github.ref == format('refs/heads/{0}', github.event.repository.default_branch)"


@pytest.mark.parametrize("name", NAMES)
def test_every_job_runs_only_on_the_default_branch(name):
    # A dispatch on another branch would run that branch's policy, scripts and CODEOWNERS with a
    # write token. deliver.yml has the same guard.
    for job_id, job in jobs(name).items():
        assert GUARD in str(job.get("if")), (name, job_id)


def test_the_release_is_checked_before_uv_lock_runs():
    body = runs(jobs("dependency-update.yml")["make"])
    assert "dep_update.py release" in body
    assert body.index("dep_update.py release") < body.index("dep_update.py make")


def test_the_release_is_checked_before_the_gate_image_is_built_and_gates_wait_for_it():
    check = jobs("dependency-update.yml")["check"]
    body = runs(check)
    assert body.index("dep_update.py release") < body.index("docker build")
    for step in steps(check):
        if "docker build" in step.get("run", "") or "run_gates.py" in step.get("run", ""):
            assert "steps.release.outputs.ok == 'true'" in str(step.get("if")), step.get("name")


def test_the_release_check_records_its_result_and_the_tip_it_saw():
    body = runs(jobs("dependency-update.yml")["check"])
    assert "release.json" in body and "default_tip" in body


def test_the_release_floor_is_a_variable_with_the_real_value_as_default():
    wf = text("dependency-update.yml")
    assert "${{ vars.FACTORY_DEP_MIN_AGE || '7d' }}" in wf
    for job_id in ("make", "check"):
        assert "FACTORY_DEP_MIN_AGE" in str(jobs("dependency-update.yml")[job_id]), job_id


def test_the_gate_image_installs_no_source_archive_of_a_registry_package():
    dockerfile = (ROOT / "factory" / "agent.Dockerfile").read_text()
    assert re.search(r"uv sync [^\n]*--frozen[^\n]*--no-build\b", dockerfile)


@pytest.mark.parametrize("job_id", ["make", "check"])
def test_uv_does_not_cache_in_the_jobs_that_may_run_a_package(job_id):
    setup = [
        s
        for s in steps(jobs("dependency-update.yml")[job_id])
        if str(s.get("uses", "")).startswith("astral-sh/setup-uv@")
    ]
    assert setup and all(s["with"].get("enable-cache") is False for s in setup)


def test_the_decision_reads_the_default_branch_tip_and_the_merge_checks_it_again():
    decide = jobs("dependency-update.yml")["decide"]
    body = runs(decide)
    assert "dep_update.py facts" in body and "--tip" in body
    merge = [s for s in steps(decide) if "gh pr merge" in s.get("run", "")][0]["run"]
    assert "branches/" in merge and merge.index("branches/") < merge.index("gh pr merge")


def test_collect_does_not_need_the_codeowners_file_from_the_default_branch():
    body = runs(jobs("dependency-update.yml")["decide"])
    assert "autonomy_events.py collect" in body and "--codeowners" not in body
