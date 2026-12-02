"""Module 10: the delivery folder and the cluster scripts are policy, and the app image is pinned.

An agent's change that touches `deploy/` would change what runs in the cluster without a build,
and `cluster/` holds the scripts that guard which cluster is used. Both are a person's change.
"""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FACTORY = ROOT / "factory"
sys.path.insert(0, str(FACTORY))
import changed_paths  # noqa: E402
import protected_paths  # noqa: E402
import risk  # noqa: E402
import supply_chain_check  # noqa: E402


@pytest.mark.parametrize(
    "path",
    [
        "deploy/courseflow/kustomization.yaml",
        "deploy/courseflow/rollout.yaml",
        "deploy/argocd/application.yaml",
        "Deploy/courseflow/rollout.yaml",
        "cluster/create.sh",
        "cluster/versions.env",
        "cluster/watcher-rbac.yaml",
    ],
)
def test_the_delivery_folder_and_the_cluster_scripts_are_protected_and_tier_high(path):
    assert protected_paths.is_protected(path)
    assert risk.classify_path(path) == "high"


def test_an_app_file_named_deploy_is_not_caught_by_the_new_rule():
    assert not protected_paths.is_protected("app/deploy.py")
    assert not protected_paths.is_protected("docs/deploy/notes.md")


def test_the_app_dockerfile_is_checked_for_pinned_images(tmp_path):
    (tmp_path / "factory").mkdir()
    (tmp_path / "factory" / "agent.Dockerfile").write_text("FROM scratch\n")
    (tmp_path / "Dockerfile").write_text("FROM python:3.12-slim\n")
    cmd = [sys.executable, str(FACTORY / "supply_chain_check.py"), "images", "--root"]
    done = subprocess.run([*cmd, str(tmp_path)], capture_output=True, text=True)
    assert done.returncode == 1
    assert "UNPINNED Dockerfile: python:3.12-slim" in done.stdout


def test_the_app_dockerfile_in_this_repository_is_pinned():
    result = supply_chain_check.check_dockerfile("Dockerfile", (ROOT / "Dockerfile").read_text())
    assert result["ok"], result["findings"]


# --- Security fix 3: `pins` also checks the images that an action starts from its inputs ---

QEMU = "docker/setup-qemu-action@99012661954931238ded8c8b007157a8430204e1"
BUILDX = "docker/setup-buildx-action@f87e5991a6d7451dcb8d9637bfbc97413f497069"
BINFMT = "docker.io/tonistiigi/binfmt@sha256:" + "ab" * 32
BUILDKIT = "image=moby/buildkit@sha256:" + "cd" * 32


def workflow(qemu_with=None, buildx_with=None):
    def step(uses, given):
        entry = {"uses": uses}
        if given is not None:
            entry["with"] = given
        return entry

    import yaml

    return yaml.safe_dump(
        {
            "on": "push",
            "jobs": {
                "b": {
                    "runs-on": "ubuntu-latest",
                    "steps": [
                        step(QEMU, qemu_with),
                        step(BUILDX, buildx_with),
                    ],
                }
            },
        }
    )


def findings(text):
    return supply_chain_check.check_pins("w.yml", text)["findings"]


def test_pinned_action_inputs_pass():
    assert findings(workflow({"image": BINFMT}, {"driver-opts": BUILDKIT})) == []


@pytest.mark.parametrize(
    "given",
    [
        {"image": "tonistiigi/binfmt:latest"},
        {"image": "docker.io/tonistiigi/binfmt"},
        {"image": "docker.io/tonistiigi/binfmt@sha256:abc"},
        None,  # the action's default is :latest
        {"platforms": "arm64"},
    ],
    ids=["tag", "no-tag", "short-digest", "missing-with", "missing-image"],
)
def test_an_unpinned_or_missing_qemu_image_is_flagged(given):
    found = findings(workflow(given, {"driver-opts": BUILDKIT}))
    assert [f["where"] for f in found] == ["b/0/image"], found


@pytest.mark.parametrize(
    "given",
    [
        {"driver-opts": "image=moby/buildkit:buildx-stable-1"},
        {"driver-opts": "network=host\nimage=moby/buildkit:master"},
        {"driver-opts": "image=moby/buildkit@sha256:abc"},
        {"driver-opts": "network=host"},  # no image= means the action's moving default
        None,
    ],
    ids=["tag", "second-line", "short-digest", "no-image", "missing-with"],
)
def test_an_unpinned_or_missing_buildkit_image_is_flagged(given):
    found = findings(workflow({"image": BINFMT}, given))
    assert [f["where"] for f in found] == ["b/1/driver-opts"], found


def test_any_other_image_input_must_also_be_a_digest():
    import yaml

    text = yaml.safe_dump(
        {
            "on": "push",
            "jobs": {
                "b": {
                    "runs-on": "x",
                    "steps": [{"uses": "some/action@" + "e" * 40, "with": {"image": "alpine:3"}}],
                }
            },
        }
    )
    assert [f["where"] for f in findings(text)] == ["b/0/image"]


def test_the_pins_command_reports_an_unpinned_input_and_fails(tmp_path):
    (tmp_path / "w.yml").write_text(workflow({"image": "tonistiigi/binfmt:latest"}, None))
    done = subprocess.run(
        [
            sys.executable,
            str(FACTORY / "supply_chain_check.py"),
            "pins",
            "--workflows",
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 1
    assert "UNPINNED w.yml b/0/image: tonistiigi/binfmt:latest" in done.stdout
    assert "UNPINNED w.yml b/1/driver-opts" in done.stdout


# --- Security fix 4: the files that produce the canary's signal are policy files ---
#
# The analysis and the watcher read the release's own /metrics and its own request log, so a
# change that stops counting 5xx would make the release pass its own analysis. These files are a
# person's change, in the one list that every check reads.

SIGNAL_FILES = ["app/metrics.py", "app/logs.py"]


@pytest.mark.parametrize("path", [*SIGNAL_FILES, "App/Metrics.py", "app/LOGS.py"])
def test_the_files_that_report_the_release_health_are_protected_and_tier_high(path):
    assert protected_paths.is_protected(path)
    assert risk.classify_path(path) == "high"


@pytest.mark.parametrize("path", SIGNAL_FILES)
def test_the_blast_radius_check_refuses_an_unattended_change_to_them(path):
    reason = changed_paths.classify("M", path, existing={path})
    assert reason and "policy file" in reason


def test_other_app_files_stay_open_to_an_unattended_change():
    for path in ("app/bookings.py", "app/main.py", "app/db.py", "app/metrics_helpers.py"):
        assert not protected_paths.is_protected(path), path
        assert changed_paths.classify("M", path, existing={path}) is None, path
    assert not protected_paths.is_protected("docs/app/metrics.py")
    assert not protected_paths.is_protected("tests/app/logs.py")


def test_the_list_that_names_them_is_the_one_every_check_reads():
    assert set(SIGNAL_FILES) <= set(protected_paths.PROTECTED_FILES)
    for module in ("changed_paths", "risk", "scan_gate"):
        text = (FACTORY / f"{module}.py").read_text()
        assert "protected_paths" in text, module
        assert "app/metrics.py" not in text, f"{module} keeps its own copy of the list"


# --- Minor 12: .dockerignore is an allow-list ---


def dockerignore_rules():
    lines = (ROOT / ".dockerignore").read_text().splitlines()
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


def test_dockerignore_ignores_everything_first_and_lets_in_only_what_the_dockerfile_copies():
    import re

    rules = dockerignore_rules()
    assert rules[0] == "*"
    allowed = {r[1:].rstrip("/") for r in rules if r.startswith("!")}
    copied = set()
    for line in (ROOT / "Dockerfile").read_text().splitlines():
        words = line.split()
        if words and words[0].upper() == "COPY" and not any(w.startswith("--from") for w in words):
            sources = [w for w in words[1:-1] if not w.startswith("--")]
            copied |= {re.sub(r"^\./", "", s).rstrip("/") for s in sources}
    assert copied == {"pyproject.toml", "uv.lock", "app"}
    assert allowed == copied, (allowed, copied)


def test_dockerignore_keeps_secrets_and_the_factory_out_even_if_a_copy_dot_is_added_later():
    rules = dockerignore_rules()
    for name in (".env", ".factory-run", "factory", ".git", "tests", "deploy", "cluster"):
        assert f"!{name}" not in rules and f"!{name}/" not in rules
    # inside the allowed folder, compiled files and databases still stay out
    assert any("__pycache__" in r for r in rules)
    assert any(r.endswith(".db") for r in rules)
