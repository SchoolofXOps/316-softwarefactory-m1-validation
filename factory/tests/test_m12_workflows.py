"""Module 12: explore.yml, ratchet.yml and retro.yml, checked the way a reviewer would otherwise
check them by eye. The heart of it is that no maintenance run starts another fix run:

  - none of the three listens to an event its own output causes (a pull request, a label, a
    comment, a workflow run), and none can dispatch a workflow (no `actions: write`);
  - every write uses the job's own GITHUB_TOKEN, whose events start no workflow;
  - explore writes only labels from a fixed set, never `factory:build`;
  - retro skips a maintenance pull request, so merging its own proposal starts nothing;
  - the pull requests they open touch policy files, so the rework loop hands them to a person.
"""

import json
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
MAINTENANCE = ("explore.yml", "ratchet.yml", "retro.yml")
pytestmark = pytest.mark.skipif(
    not all((DIR / n).exists() for n in MAINTENANCE), reason="workflows are not installed"
)


def load(name):
    document = yaml.safe_load((DIR / name).read_text())
    document["on"] = document.pop(True, document.get("on"))  # YAML 1.1 reads `on` as true
    return document


def jobs(name):
    return load(name)["jobs"]


def all_steps(name):
    for job_id, job in jobs(name).items():
        for item in job.get("steps") or []:
            yield job_id, item


def text_of(name):
    return (DIR / name).read_text()


# --- triggers -------------------------------------------------------------------------------------


def test_explore_starts_on_a_new_ticket_or_by_hand_only():
    on = load("explore.yml")["on"]
    assert set(on) == {"issues", "workflow_dispatch"}
    assert on["issues"]["types"] == ["opened"]


def test_ratchet_runs_by_hand_only_with_no_schedule():
    # No schedule on purpose: a repository left running after the course would spend a model
    # run every day on the learner's subscription. A team that wants a daily ratchet adds a
    # schedule trigger itself, knowing what it costs.
    on = load("ratchet.yml")["on"]
    assert set(on) == {"workflow_dispatch"}


def test_retro_runs_after_a_push_to_main_or_by_hand():
    on = load("retro.yml")["on"]
    assert set(on) == {"push", "workflow_dispatch"}
    assert on["push"]["branches"] == ["main"]


@pytest.mark.parametrize("name", MAINTENANCE)
def test_no_maintenance_workflow_listens_to_what_its_own_output_causes(name):
    on = load(name)["on"]
    for event in ("pull_request", "pull_request_target", "issue_comment", "workflow_run",
                  "pull_request_review", "check_run", "status", "label"):  # fmt: skip
        assert event not in on, (name, event)
    if "issues" in on:
        assert "labeled" not in on["issues"]["types"]


# --- no chaining ----------------------------------------------------------------------------------


@pytest.mark.parametrize("name", MAINTENANCE)
def test_no_maintenance_job_can_dispatch_a_workflow(name):
    for job_id, job in jobs(name).items():
        assert (job.get("permissions") or {}).get("actions") != "write", (name, job_id)
    for job_id, item in all_steps(name):  # the header may say how to start it by hand
        run = item.get("run") or ""
        assert "gh workflow run" not in run and "/dispatches" not in run, (name, job_id)
    assert "repository_dispatch" not in load(name)["on"]


@pytest.mark.parametrize("name", MAINTENANCE)
def test_every_write_uses_the_jobs_own_token(name):
    for job_id, item in all_steps(name):
        token = (item.get("env") or {}).get("GH_TOKEN")
        if token is not None:
            assert token == "${{ github.token }}", (name, job_id, item.get("name"))
    secrets = set(re.findall(r"secrets\.([A-Za-z_]+)", text_of(name)))
    assert secrets <= {"CLAUDE_CODE_OAUTH_TOKEN"}, secrets


def test_explore_writes_only_labels_from_the_fixed_set():
    for job_id, item in all_steps("explore.yml"):
        assert "factory:build" not in (item.get("run") or ""), job_id
        assert "factory:build" not in json.dumps(item.get("env") or {}), job_id
    label_job = jobs("explore.yml")["label"]
    run = "\n".join(s.get("run", "") for s in label_job["steps"])
    assert "explore_result.py labels" in run  # the labels come from the trusted script's set


def test_explore_never_pushes_or_opens_a_pull_request():
    text = text_of("explore.yml")
    assert "git push" not in text and "gh pr create" not in text
    for job_id, job in jobs("explore.yml").items():
        perms = job.get("permissions") or {}
        assert perms.get("contents") in (None, "read"), job_id
        assert perms.get("pull-requests") in (None, "read"), job_id


def test_explore_throws_the_agents_patch_away():
    text = text_of("explore.yml")
    assert "changed_paths.py" not in text and "git apply" not in text
    assert "agent.patch" not in text.split("outbox.py", 1)[-1].split("upload-artifact", 1)[0]


@pytest.mark.parametrize(
    "name,label", [("ratchet.yml", "factory:ratchet"), ("retro.yml", "factory:retro")]
)
def test_maintenance_pull_requests_are_marked_and_dispatch_no_reviewer(name, label):
    text = text_of(name)
    assert "gh pr create" in text
    assert label in text and "factory:no-chain" in text
    assert "reviewer.yml" not in text and "rework.yml" not in text


def test_maintenance_branches_are_named_so_retro_can_tell_them_apart():
    assert "factory/ratchet-" in text_of("ratchet.yml")
    assert "factory/retro-" in text_of("retro.yml")


def test_the_implementer_still_needs_a_person_to_apply_the_build_label():
    on = yaml.safe_load((DIR / "implementer.yml").read_text())
    on = on.pop(True, on.get("on"))
    assert set(on) == {"issues"} and on["issues"]["types"] == ["labeled"]


# --- the trusted checks around the agent ----------------------------------------------------------


def run_of(name, job_id, sid):
    return next(s for s in jobs(name)[job_id]["steps"] if s.get("id") == sid)["run"]


def test_ratchet_judges_the_patch_for_exactly_one_file_and_removes_it_from_the_list():
    text = text_of("ratchet.yml")
    assert '--only "$FILE"' in text
    assert re.search(
        r'typecheck\.py"? remove --list candidate/factory/strict-exceptions\.txt', text
    )
    assert re.search(r'typecheck\.py"? shrink-only', text)
    assert "typecheck.py next" in text
    assert "run_gates.py" in text


def test_retro_judges_the_patch_for_agents_md_only_and_small():
    text = text_of("retro.yml")
    assert "--only AGENTS.md" in text and "--max-lines" in text
    assert "retro_gate.py decide" in text


@pytest.mark.parametrize("name", MAINTENANCE)
def test_the_stop_gate_runs_before_any_agent(name):
    text = text_of(name)
    assert "stop_controls.py gate" in text
    assert text.index("stop_controls.py gate") < text.index('sandbox.sh" agent')


@pytest.mark.parametrize("name", MAINTENANCE)
def test_agent_text_leaves_only_through_the_outbox(name):
    text = text_of(name)
    assert "outbox.py" in text
    for job_id, job in jobs(name).items():
        for item in job.get("steps") or []:
            if (item.get("uses") or "").startswith("actions/upload-artifact"):
                assert "outbox" in str(item["with"]["path"]), (name, job_id)


# --- parameters -----------------------------------------------------------------------------------


def test_every_time_bound_value_is_a_variable_with_the_real_value_as_default():
    assert "vars.FACTORY_RETRO_EVERY || '10'" in text_of("retro.yml")
    ratchet = text_of("ratchet.yml")
    assert "schedule:" not in ratchet
    assert "Started by hand only" in ratchet


# --- reviewed jobs --------------------------------------------------------------------------------


def test_every_job_that_holds_a_secret_or_writes_is_a_reviewed_entry():
    allowlist = permissions_check.load_allowlist_text(
        (ROOT / "factory" / "permissions-allowlist.json").read_text()
    )
    analysed = permissions_check.analyse_folder(DIR, allowlist)
    m12 = [f for f in analysed["findings"] if any(n in json.dumps(f) for n in MAINTENANCE)]
    assert m12 == []
    reviewed = {(j["workflow"], j["job"]) for j in allowlist["jobs"]}
    for name in MAINTENANCE:
        for job_id, job in jobs(name).items():
            perms = job.get("permissions") or {}
            if "write" in perms.values() or "secrets." in yaml.safe_dump(job):
                assert (name, job_id) in reviewed, (name, job_id)


def test_the_label_step_still_writes_needs_human_when_the_explore_job_left_nothing(tmp_path):
    """Found live: a cancelled explore run uploads no result, and the folder does not exist."""
    import shutil
    import subprocess

    script = next(
        s for s in jobs("explore.yml")["label"]["steps"] if s.get("name") == "Label and comment"
    )["run"]
    work = tmp_path / "work"
    shutil.copytree(ROOT / "factory", work / "factory", ignore=shutil.ignore_patterns("tests"))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "gh.log"
    (bin_dir / "gh").write_text(f'#!/bin/sh\necho "$@" >> "{log}"\n')
    (bin_dir / "gh").chmod(0o755)
    env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "ISSUE": "97", "STOPPED": "false",
           "STOP_TEXT": "", "RUN_URL": "u", "GITHUB_REPOSITORY": "o/r",
           "GITHUB_STEP_SUMMARY": str(tmp_path / "summary")}  # fmt: skip
    done = subprocess.run(["bash", "-e", "-c", script], cwd=work, env=env,
                          capture_output=True, text=True, check=False)  # fmt: skip
    assert done.returncode == 0, done.stderr[-500:]
    calls = log.read_text()
    assert "--add-label needs-human,explored" in calls
    assert "factory:build" not in calls
