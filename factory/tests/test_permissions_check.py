"""permissions_check.py: which job runs untrusted code, and what can it reach?

The rule under test: a job that runs untrusted code (the agent, the candidate, the gates that run
the agent's code) may not hold a write permission or a secret, unless a person has reviewed that
exact job and written it in factory/permissions-allowlist.json.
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
    assert j["untrusted_code"] is False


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
        "- run: sandbox/run-sandboxed.sh agent",
        "- run: git apply change.patch && uv run python app/x.py",
    ],
)
def test_untrusted_code_markers(step):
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


def test_trusted_job_may_write():
    assert analyse(SAFE)["ok"] is True


def test_allowlist_entry_covers_exactly_that_job_and_those_secrets():
    text = SAFE.replace(
        "- run: uv run pytest -q",
        "- run: uv run pytest -q\n        env:\n          T: ${{ secrets.SOME_TOKEN }}",
    )
    allow = {
        "jobs": [
            {
                "workflow": "w.yml",
                "job": "build",
                "secrets": ["SOME_TOKEN"],
                "write": [],
                "reason": "reviewed",
            }
        ]
    }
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
    allow = {
        "jobs": [
            {
                "workflow": "w.yml",
                "job": "a",
                "secrets": ["TOK"],
                "write": [],
                "secret_steps": ["agent"],
                "reason": "agent needs its own model credential",
            }
        ]
    }
    report = analyse(text, allow)
    assert report["ok"] is False
    assert any("gates" in f["reason"] for f in report["findings"])


def test_cli_exit_codes_and_table(tmp_path):
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ok.yml").write_text(SAFE)
    allow = tmp_path / "allow.json"
    allow.write_text('{"jobs": []}')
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
    allow = {
        "jobs": [
            {
                "workflow": "w.yml",
                "job": "build",
                "secrets": ["SOME_TOKEN"],
                "write": [],
                "open": True,
                "reason": "not hardened yet",
            }
        ]
    }
    report = analyse(text, allow)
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
