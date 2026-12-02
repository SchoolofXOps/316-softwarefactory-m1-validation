"""permissions_check.py: which job runs untrusted code, and what can it reach?

The rule under test: every job is untrusted until a person has reviewed that exact job and written
it, with its hash, in factory/permissions-allowlist.json. An untrusted job may hold no write
permission, secret or environment. Some things are refused in every job, reviewed or not.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "factory"))
import permissions_check as pc  # noqa: E402

SAFE = """
name: t
on: workflow_dispatch
permissions: {}
jobs:
  build:
    runs-on: ubuntu-latest
    permissions:
      contents: read
    steps:
      - run: uv run pytest -q
  publish:
    runs-on: ubuntu-latest
    permissions:
      contents: write
    steps:
      - run: git push
"""


def analyse(text, allow=None, name="w.yml"):
    return pc.analyse_workflow(name, text, allow or {"jobs": []})


def reviewed(text, job_name, name="w.yml", **extra):
    """An allowlist entry for the job exactly as it is now."""
    entry = {"workflow": name, "job": job_name, "secrets": [], "write": [], "reason": "reviewed"}
    return {**entry, "sha256": pc.job_digest(text, job_name), **extra}


def job(report, name):
    return next(j for j in report["jobs"] if j["job"] == name)


def test_reads_permissions_secrets_and_environment():
    text = """
on: push
permissions: {}
jobs:
  fetch:
    runs-on: ubuntu-latest
    environment: evaluator
    permissions: {contents: read, pull-requests: write}
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
        with:
          token: ${{ secrets.EVALUATOR_TOKEN }}
"""
    j = job(analyse(text), "fetch")
    assert j["permissions"] == {"contents": "read", "pull-requests": "write"}
    assert j["secrets"] == ["EVALUATOR_TOKEN"]
    assert j["environment"] == "evaluator"
    assert j["write_permissions"] == ["pull-requests"]
    assert j["untrusted_code"] is True  # nobody has reviewed it
    allow = {"jobs": [reviewed(text, "fetch")]}
    assert job(analyse(text, allow), "fetch")["untrusted_code"] is False


def test_top_level_empty_permissions_is_inherited():
    text = "on: push\npermissions: {}\njobs:\n  a:\n    runs-on: x\n    steps:\n      - run: echo\n"
    assert job(analyse(text), "a")["permissions"] == {}


def test_no_permissions_key_anywhere_means_the_default_token_and_counts_as_write():
    text = "on: push\njobs:\n  a:\n    runs-on: x\n    steps:\n      - run: echo\n"
    j = job(analyse(text), "a")
    assert j["permissions"] == "default"
    assert j["write_permissions"] == ["default (unset: the repository's default token)"]


def test_write_all_is_write():
    text = "on: push\npermissions: write-all\njobs:\n  a:\n    runs-on: x\n    steps:\n      - run: echo\n"  # noqa: E501
    assert job(analyse(text), "a")["write_permissions"] == ["write-all"]


@pytest.mark.parametrize(
    "step",
    [
        "- uses: anthropics/claude-code-action@4411a9e9b0283becf4b924f7bce360fd7756c78c",
        "- run: uv run pytest -q",
        "- run: uv run --no-project python factory/run_gates.py --round 0",
        "- run: python3 evaluator/runner.py --candidate c",
        "- run: sandbox/sandbox.sh agent",
        "- run: make",
        "- run: git apply change.patch && uv run python app/x.py",
    ],
)
def test_every_job_is_untrusted_whatever_its_steps_are_called(step):
    text = f"on: push\npermissions: {{}}\njobs:\n  a:\n    runs-on: x\n    steps:\n      {step}\n"
    assert job(analyse(text), "a")["untrusted_code"] is True


def test_checkout_of_the_pull_request_head_is_untrusted():
    text = """
on: pull_request
permissions: {}
jobs:
  a:
    runs-on: x
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
        with:
          ref: ${{ github.event.pull_request.head.sha }}
      - run: echo hi
"""
    assert job(analyse(text), "a")["untrusted_code"] is True


def test_fails_when_untrusted_job_has_a_write_permission():
    text = SAFE.replace("contents: read", "contents: write", 1)
    report = analyse(text)
    assert report["ok"] is False
    assert any(f["job"] == "build" and "write" in f["reason"] for f in report["findings"])


def test_fails_when_untrusted_job_has_a_secret():
    text = SAFE.replace(
        "- run: uv run pytest -q",
        "- run: uv run pytest -q\n        env:\n          T: ${{ secrets.SOME_TOKEN }}",
    )
    report = analyse(text)
    assert report["ok"] is False
    assert any("SOME_TOKEN" in f["reason"] for f in report["findings"])


def test_only_a_reviewed_job_may_write():
    assert analyse(SAFE)["ok"] is False
    allow = {"jobs": [reviewed(SAFE, "publish", write=["contents"])]}
    assert analyse(SAFE, allow)["ok"] is True


def test_allowlist_entry_covers_exactly_that_job_and_those_secrets():
    text = SAFE.replace(
        "- run: uv run pytest -q",
        "- run: uv run pytest -q\n        env:\n          T: ${{ secrets.SOME_TOKEN }}",
    )
    publish = reviewed(SAFE, "publish", write=["contents"])
    allow = {"jobs": [reviewed(text, "build", secrets=["SOME_TOKEN"]), publish]}
    assert analyse(text, allow)["ok"] is True
    # a second secret is not covered
    text2 = text.replace(
        "T: ${{ secrets.SOME_TOKEN }}",
        "T: ${{ secrets.SOME_TOKEN }}\n          U: ${{ secrets.OTHER }}",
    )
    assert analyse(text2, allow)["ok"] is False
    # the same entry for another workflow file does not apply
    assert analyse(text, allow, name="other.yml")["ok"] is False


def test_allowlist_entry_without_a_reason_is_rejected():
    with pytest.raises(ValueError):
        pc.load_allowlist_text(json.dumps({"jobs": [{"workflow": "w.yml", "job": "b"}]}))


def test_github_token_is_not_a_secret_but_a_write_scope_still_counts():
    text = """
on: push
permissions: {}
jobs:
  a:
    runs-on: x
    permissions: {contents: read}
    steps:
      - run: uv run pytest
        env:
          GH_TOKEN: ${{ secrets.GITHUB_TOKEN }}
"""
    j = job(analyse(text), "a")
    assert j["secrets"] == []
    assert analyse(text)["ok"] is True


def test_secret_in_a_step_that_is_not_the_allowed_step_is_a_finding():
    text = """
on: push
permissions: {}
jobs:
  a:
    runs-on: x
    steps:
      - name: agent
        uses: anthropics/claude-code-action@4411a9e9b0283becf4b924f7bce360fd7756c78c
        with:
          claude_code_oauth_token: ${{ secrets.TOK }}
      - name: gates
        run: uv run pytest
        env:
          X: ${{ secrets.TOK }}
"""
    allow = {"jobs": [reviewed(text, "a", secrets=["TOK"], secret_steps=["agent"])]}
    report = analyse(text, allow)
    assert report["ok"] is False
    assert any("gates" in f["reason"] for f in report["findings"])


def test_cli_exit_codes_and_table(tmp_path):
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ok.yml").write_text(SAFE)
    allow = tmp_path / "allow.json"
    entry = reviewed(SAFE, "publish", name="ok.yml", write=["contents"])
    allow.write_text(json.dumps({"jobs": [entry]}))
    run = subprocess.run(
        [
            sys.executable,
            str(ROOT / "factory" / "permissions_check.py"),
            "--workflows",
            str(wf),
            "--allowlist",
            str(allow),
        ],
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stderr
    assert "ok.yml" in run.stdout and "build" in run.stdout and "untrusted" in run.stdout
    (wf / "bad.yml").write_text(SAFE.replace("contents: read", "contents: write", 1))
    run = subprocess.run(
        [
            sys.executable,
            str(ROOT / "factory" / "permissions_check.py"),
            "--workflows",
            str(wf),
            "--allowlist",
            str(allow),
        ],
        capture_output=True,
        text=True,
    )
    assert run.returncode == 1
    assert "FAIL" in run.stdout


def test_unparseable_workflow_fails_closed(tmp_path):
    wf = tmp_path / "w"
    wf.mkdir()
    (wf / "x.yml").write_text("a: [unclosed\n")
    run = subprocess.run(
        [
            sys.executable,
            str(ROOT / "factory" / "permissions_check.py"),
            "--workflows",
            str(wf),
            "--allowlist",
            str(tmp_path / "none.json"),
        ],
        capture_output=True,
        text=True,
    )
    assert run.returncode == 2


def test_an_entry_marked_open_passes_but_is_reported_as_a_known_hole():
    text = SAFE.replace(
        "- run: uv run pytest -q",
        "- run: uv run pytest -q\n        env:\n          T: ${{ secrets.SOME_TOKEN }}",
    )
    extra = {"secrets": ["SOME_TOKEN"], "open": True, "reason": "not hardened yet"}
    publish = reviewed(SAFE, "publish", write=["contents"])
    report = analyse(text, {"jobs": [reviewed(text, "build", **extra), publish]})
    assert report["ok"] is True
    assert report["open"] == [{"workflow": "w.yml", "job": "build", "reason": "not hardened yet"}]
    assert "OPEN w.yml / build" in pc.render(report)


def test_the_shipped_allowlist_has_a_reason_for_every_entry_and_covers_the_shipped_workflows():
    root = Path(__file__).resolve().parents[2]
    allow_path = root / "factory" / "permissions-allowlist.json"
    workflows = root / ".github" / "workflows"
    if not allow_path.exists() or not workflows.exists():
        pytest.skip("not installed in a repository")
    allow = pc.load_allowlist_text(allow_path.read_text())
    assert all(e["reason"] for e in allow["jobs"])
    result = pc.analyse_folder(workflows, allow)
    assert result["ok"], result["findings"]


# ---- Module 9 security fixes: each of these passed the first version of this check --------------
PIN = "3d3c42e5aac5ba805825da76410c181273ba90b1"


def wf(steps="", on="push", top="permissions: {}", job_keys=""):
    body = "".join(f"      {line}\n" for line in steps.splitlines())
    keys = "".join(f"    {line}\n" for line in job_keys.splitlines())
    tail = f"    runs-on: x\n    steps:\n{body}" if steps else ""
    return f"on: {on}\n{top}\njobs:\n  a:\n{keys}{tail}"


NEEDS_A_REVIEW = {
    "the sandbox wrapper, write-all and a secret": wf(
        "- run: sandbox/sandbox.sh agent\n  env:\n    T: ${{ secrets.X }}",
        top="permissions: write-all",
    ),
    "a checkout of an input, then make": wf(
        f"- uses: actions/checkout@{PIN}\n  with:\n    ref: ${{{{ inputs.head_sha }}}}\n"
        "    persist-credentials: false\n- run: make",
        on="workflow_dispatch",
        top="permissions: {contents: write}",
    ),
    "a secret in the environment of the workflow": wf(
        "- run: make", top="permissions: {}\nenv:\n  T: ${{ secrets.X }}"
    ),
    "a secret in the environment of the job": wf(
        "- run: make", job_keys="env:\n  T: ${{ secrets.X }}"
    ),
    "a secret named in brackets": wf("- run: make\n  env:\n    T: ${{ secrets['X'] }}"),
    "a secret named in capitals": wf("- run: make\n  env:\n    T: ${{ SECRETS.X }}"),
    "an environment": wf("- run: make", job_keys="environment: evaluator"),
    "another workflow": wf(job_keys=f"uses: o/r/.github/workflows/x.yml@{PIN}"),
}
ALWAYS_REFUSED = {
    "pull_request_target": wf("- run: gh pr checkout 1 && make", on="pull_request_target"),
    "pull_request_target in a list": wf("- run: make", on="[push, pull_request_target]"),
    "every secret at once": wf("- run: make\n  env:\n    T: ${{ toJSON(secrets) }}"),
    "a computed secret name": wf("- run: make\n  env:\n    T: ${{ secrets[inputs.name] }}"),
    "inherited secrets": wf(
        job_keys=f"uses: o/r/.github/workflows/x.yml@{PIN}\nsecrets: inherit"
    ),
    "a local action given a secret": wf("- uses: ./act\n  with:\n    t: ${{ secrets.X }}"),
    "a checkout that keeps its credentials": wf(f"- uses: actions/checkout@{PIN}\n- run: make"),
    "credentials kept by a string": wf(
        f"- uses: Actions/Checkout@{PIN}\n  with:\n    persist-credentials: 'true'"
    ),
    "an expression in a command": wf("- run: echo ${{ github.event.issue.title }}"),
    "an output in a command": wf("- run: |\n    echo ${{ steps.a.outputs.b }}"),
    "an expression in a script": wf(
        f"- uses: actions/github-script@{PIN}\n  with:\n    script: log(${{{{ inputs.x }}}})"
    ),
}


@pytest.mark.parametrize("text", NEEDS_A_REVIEW.values(), ids=NEEDS_A_REVIEW)
def test_this_job_fails_until_a_person_has_reviewed_it(text):
    assert analyse(text)["ok"] is False
    allow = {"jobs": [reviewed(text, "a", secrets=["X"], write=["contents", "write-all"])]}
    assert analyse(text, allow)["ok"] is True, analyse(text, allow)["findings"]


@pytest.mark.parametrize("text", ALWAYS_REFUSED.values(), ids=ALWAYS_REFUSED)
def test_this_is_refused_even_in_a_reviewed_job(text):
    assert analyse(text)["ok"] is False
    allow = {"jobs": [reviewed(text, "a", secrets=["X"])]}
    assert analyse(text, allow)["ok"] is False


def test_a_review_covers_the_content_of_the_job_and_not_its_names():
    text = wf("- name: deploy\n  id: d\n  run: make safe\n  env:\n    T: ${{ secrets.X }}")
    allow = {"jobs": [reviewed(text, "a", secrets=["X"], secret_steps=["d"])]}
    assert analyse(text, allow)["ok"] is True
    for changed in (
        text.replace("make safe", "make other"),  # the step's names are the same
        text.replace("on: push", "on: issue_comment"),
        text.replace("permissions: {}", "permissions: {}\nenv: {A: b}"),
        text.replace("permissions: {}", "permissions: {}\ndefaults: {run: {shell: sh}}"),
    ):
        report = analyse(changed, allow)
        assert report["ok"] is False
        assert any("changed since" in f["reason"] for f in report["findings"])


def test_an_allowlist_entry_without_a_hash_is_rejected():
    entry = {"workflow": "w.yml", "job": "a", "reason": "reviewed"}
    with pytest.raises(ValueError):
        pc.load_allowlist_text(json.dumps({"jobs": [entry]}))


def test_no_workflow_to_check_is_an_error(tmp_path):
    (tmp_path / "empty").mkdir()
    for folder in ("missing", "empty"):
        with pytest.raises(ValueError):
            pc.analyse_folder(tmp_path / folder, {"jobs": []})
        cmd = [sys.executable, str(ROOT / "factory/permissions_check.py"), "--workflows"]
        assert subprocess.run([*cmd, str(tmp_path / folder)], capture_output=True).returncode == 2


def test_the_hashes_can_be_printed_for_the_person_who_reviews(tmp_path):
    (tmp_path / "w.yml").write_text(SAFE)
    cmd = [sys.executable, str(ROOT / "factory/permissions_check.py"), "--digests"]
    done = subprocess.run([*cmd, "--workflows", str(tmp_path)], capture_output=True, text=True)
    assert f"{pc.job_digest(SAFE, 'publish')}  w.yml  publish" in done.stdout


def test_a_pull_request_that_empties_scan_yml_is_still_caught_by_the_trusted_check(tmp_path):
    (tmp_path / "scan.yml").write_text(wf("- run: echo all good", on="pull_request"))
    (tmp_path / "new.yml").write_text(NEEDS_A_REVIEW["a secret named in brackets"])
    allow = pc.load_allowlist_text((ROOT / "factory/permissions-allowlist.json").read_text())
    result = pc.analyse_folder(tmp_path, allow)
    found = {(f["workflow"], f["job"]) for f in result["findings"]}
    assert {("new.yml", "a"), ("scan.yml", "scan"), ("scan.yml", "policy")} <= found


def test_a_reviewed_job_that_is_gone_is_a_finding(tmp_path):
    (tmp_path / "w.yml").write_text(SAFE)
    allow = {"jobs": [reviewed(SAFE, "publish", write=["contents"])]}
    assert pc.analyse_folder(tmp_path, allow)["ok"] is True
    allow["jobs"].append({**allow["jobs"][0], "workflow": "gone.yml"})
    assert pc.analyse_folder(tmp_path, allow)["ok"] is False


def test_a_link_in_place_of_the_workflows_is_refused(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (real / "w.yml").write_text(SAFE)
    (tmp_path / "folder").symlink_to(real)
    (tmp_path / "files").mkdir()
    (tmp_path / "files/w.yml").symlink_to(real / "w.yml")
    for name in ("folder", "files"):
        with pytest.raises(ValueError, match="link"):
            pc.workflow_files(tmp_path / name)
