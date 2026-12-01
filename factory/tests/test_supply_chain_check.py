"""supply_chain_check.py: every action pinned to a commit, and a policy for lock-file changes."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

FACTORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FACTORY))
import supply_chain_check as sc  # noqa: E402

SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"


def wf(*uses):
    steps = "".join(f"      - uses: {u}\n" for u in uses)
    return f"on: push\njobs:\n  a:\n    runs-on: x\n    steps:\n{steps}"


def test_pinned_actions_pass():
    assert sc.check_pins("w.yml", wf(f"actions/checkout@{SHA} # v7", "./local-action"))["ok"]


@pytest.mark.parametrize(
    "ref",
    [
        "actions/checkout@v4",
        "actions/checkout@main",
        "actions/checkout@3d3c42e",
        "actions/checkout",
        f"actions/checkout@{SHA.upper()}",
        "docker://alpine:3.20",
        "owner/repo/sub@v1",
    ],
)
def test_unpinned_actions_fail(ref):
    result = sc.check_pins("w.yml", wf(ref))
    assert not result["ok"] and result["findings"][0]["uses"] == ref


def test_docker_reference_pinned_by_digest_passes():
    assert sc.check_pins("w.yml", wf("docker://alpine@sha256:" + "a" * 64))["ok"]


def test_reusable_workflow_must_be_pinned_too():
    text = "on: push\njobs:\n  a:\n    uses: org/repo/.github/workflows/x.yml@main\n"
    assert not sc.check_pins("w.yml", text)["ok"]
    text = f"on: push\njobs:\n  a:\n    uses: org/repo/.github/workflows/x.yml@{SHA}\n"
    assert sc.check_pins("w.yml", text)["ok"]


def lock(*pkgs):
    out = "version = 1\n"
    for name, version, source in pkgs:
        out += f'\n[[package]]\nname = "{name}"\nversion = "{version}"\nsource = {source}\n'
        out += (
            'wheels = [{ url = "https://files.pythonhosted.org/x.whl", hash = "sha256:'
            + "b" * 64
            + '" }]\n'
        )
    return out


REG = '{ registry = "https://pypi.org/simple" }'


def test_unchanged_lock_is_clean():
    a = lock(("fastapi", "0.115.0", REG))
    r = sc.check_lock(a, a)
    assert r["ok"] and r["added"] == [] and r["changed"] == []


def test_added_and_bumped_packages_are_listed_and_need_a_person():
    base = lock(("fastapi", "0.115.0", REG))
    head = lock(("fastapi", "0.116.0", REG), ("left-pad", "1.0.0", REG))
    r = sc.check_lock(base, head)
    assert r["added"] == ["left-pad 1.0.0"] and r["changed"] == ["fastapi 0.115.0 -> 0.116.0"]
    assert r["needs_person"] is True and r["ok"] is True


@pytest.mark.parametrize(
    "source",
    [
        '{ git = "https://example.invalid/x.git" }',
        '{ url = "https://example.invalid/x.whl" }',
        '{ path = "../x" }',
        '{ registry = "https://evil.invalid/simple" }',
    ],
)
def test_a_package_from_anywhere_but_the_default_index_fails(source):
    r = sc.check_lock(lock(), lock(("x", "1.0.0", source)))
    assert not r["ok"] and "x" in r["findings"][0]["reason"]


def test_a_package_with_no_hash_fails():
    head = 'version = 1\n\n[[package]]\nname = "x"\nversion = "1.0.0"\nsource = ' + REG + "\n"
    assert not sc.check_lock("version = 1\n", head)["ok"]


def test_unparseable_lock_fails_closed():
    assert not sc.check_lock("version = 1\n", "not [valid")["ok"]


def test_cli_pins(tmp_path):
    d = tmp_path / "w"
    d.mkdir()
    (d / "a.yml").write_text(wf("actions/checkout@v4"))
    run = subprocess.run(
        [sys.executable, str(FACTORY / "supply_chain_check.py"), "pins", "--workflows", str(d)],
        capture_output=True,
        text=True,
    )
    assert run.returncode == 1 and "a.yml" in run.stdout
    (d / "a.yml").write_text(wf(f"actions/checkout@{SHA}"))
    run = subprocess.run(
        [sys.executable, str(FACTORY / "supply_chain_check.py"), "pins", "--workflows", str(d)],
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0


def test_cli_lock(tmp_path):
    base, head = tmp_path / "base.lock", tmp_path / "head.lock"
    base.write_text(lock())
    head.write_text(lock(("x", "1.0.0", '{ git = "https://example.invalid/x.git" }')))
    run = subprocess.run(
        [
            sys.executable,
            str(FACTORY / "supply_chain_check.py"),
            "lock",
            "--base",
            str(base),
            "--head",
            str(head),
        ],
        capture_output=True,
        text=True,
    )
    assert run.returncode == 1
    assert json.loads(run.stdout)["ok"] is False
