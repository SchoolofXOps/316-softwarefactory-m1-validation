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


# ---- Module 9 security fixes --------------------------------------------------------------------
FILES = "https://files.pythonhosted.org/packages/x"


def package(name="x", version="1.0.0", source=REG, wheels=None, sdist=None):
    out = f'\n[[package]]\nname = "{name}"\nversion = "{version}"\nsource = {source}\n'
    if sdist:
        out += f"sdist = {sdist}\n"
    return out + f"wheels = [{', '.join(wheels or [artifact()])}]\n"


def artifact(url=f"{FILES}/x.whl", digest="sha256:" + "b" * 64):
    return f'{{ url = "{url}", hash = "{digest}" }}'


def check(base, head):
    return sc.check_lock("version = 1\n" + base, "version = 1\n" + head)


def test_a_new_hash_or_url_at_the_same_version_is_a_change_that_needs_a_person():
    for other in (artifact(digest="sha256:" + "c" * 64), artifact(url=f"{FILES}/y.whl")):
        r = check(package(), package(wheels=[other]))
        assert r["needs_person"] is True and r["changed"], r


def test_a_second_record_with_the_same_name_does_not_hide_the_first():
    bad = package(source='{ url = "https://example.invalid/x.whl" }')
    for head in (bad + package(), package() + bad):
        r = check(package(), head)
        assert r["ok"] is False and r["needs_person"] is True
    r = check(package(), package(version="2.0.0") + package())
    assert r["added"] == ["x 2.0.0"] and r["needs_person"] is True


@pytest.mark.parametrize(
    "bad",
    [
        f'{{ url = "{FILES}/y.whl" }}',
        artifact(digest="md5:abc"),
        artifact(digest="sha256:short"),
        artifact(url="https://files.pythonhosted.org.example.invalid/y.whl"),
        artifact(url="http://files.pythonhosted.org/y.whl"),
        artifact(url="https://files.pythonhosted.org@example.invalid/y.whl"),
    ],
)
def test_every_file_of_a_package_needs_a_sha256_and_the_indexs_own_host(bad):
    assert check("", package(wheels=[artifact(), bad]))["ok"] is False
    assert check("", package(sdist=bad))["ok"] is False


@pytest.mark.parametrize(
    "line",
    [
        "FROM node:22-slim", "FROM node", "FROM --platform=linux/amd64 node:22 AS base",
        "COPY --from=ghcr.io/astral-sh/uv:0.6.12 /uv /bin/uv",
        "copy --chown=a:a --from=img:1 /a /b",
        "RUN --mount=type=bind,from=img:1,target=/x true", "FROM ${BASE}",
    ],
)  # fmt: skip
def test_an_image_by_tag_in_a_dockerfile_fails(line):
    assert sc.check_dockerfile("Dockerfile", line + "\n")["ok"] is False


def test_images_by_digest_and_names_of_earlier_stages_pass():
    digest = "@sha256:" + "a" * 64
    text = (
        f"FROM node:22{digest} AS base\nFROM base\nCOPY --from=uv{digest} /uv /uv\n"
        "COPY --from=base /a /b\nCOPY --from=0 /a /b\nFROM scratch\n"
    )
    assert sc.check_dockerfile("Dockerfile", text)["ok"] is True
    continued = f"COPY \\\n  --from=img:1 \\\n  /a /b\nFROM a{digest}\n"
    assert sc.check_dockerfile("Dockerfile", continued)["ok"] is False


@pytest.mark.parametrize(
    "keys",
    ["container: node:22", "container: {image: 'node:22'}", "services: {db: {image: 'pg:16'}}"],
)
def test_a_container_or_service_image_by_tag_fails(keys):
    text = f"on: push\njobs:\n  a:\n    {keys}\n    steps: []\n"
    assert sc.check_pins("w.yml", text)["ok"] is False
    pinned = text.replace(":22", "@sha256:" + "a" * 64).replace(":16", "@sha256:" + "a" * 64)
    assert sc.check_pins("w.yml", pinned)["ok"] is True


def test_actions_used_inside_a_local_action_are_checked(tmp_path):
    (tmp_path / ".github/workflows").mkdir(parents=True)
    (tmp_path / ".github/workflows/w.yml").write_text(wf(f"actions/checkout@{SHA}"))
    act = tmp_path / ".github/actions/mine"
    act.mkdir(parents=True)
    (act / "action.yml").write_text(
        "runs:\n  using: composite\n  steps:\n    - uses: actions/cache@v4\n"
    )
    cmd = [sys.executable, str(FACTORY / "supply_chain_check.py"), "pins", "--workflows"]
    done = subprocess.run([*cmd, ".github/workflows"], cwd=tmp_path, capture_output=True, text=True)
    assert done.returncode == 1 and "actions/cache@v4" in done.stdout


def test_the_factorys_own_dockerfiles_are_pinned_and_a_missing_folder_is_an_error(tmp_path):
    cmd = [sys.executable, str(FACTORY / "supply_chain_check.py"), "images", "--root"]
    done = subprocess.run([*cmd, str(FACTORY.parent)], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout
    assert subprocess.run([*cmd, str(tmp_path)], capture_output=True).returncode == 2
    cmd = [sys.executable, str(FACTORY / "supply_chain_check.py"), "pins", "--workflows"]
    assert subprocess.run([*cmd, str(tmp_path / "no")], capture_output=True).returncode == 2
