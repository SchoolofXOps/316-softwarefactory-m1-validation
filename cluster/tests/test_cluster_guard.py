"""The cluster scripts touch one cluster only: factory-m10, through their own kubeconfig file.

Most laptops that take this course already run other clusters. These tests run the real scripts
with fake `kind` and `kubectl` programs first on PATH. The fakes record every call. `kubectl
config ...` is passed to the real kubectl (it only reads the file it is given), so the scripts'
own reading of the kubeconfig is tested for real. Nothing here reaches a cluster.
"""

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CLUSTER = ROOT / "cluster"
REAL_KUBECTL = shutil.which("kubectl")
pytestmark = pytest.mark.skipif(REAL_KUBECTL is None, reason="kubectl is not installed")

KUBECONFIG = """apiVersion: v1
kind: Config
clusters:
- cluster:
    server: {server}
  name: {ctx}
contexts:
- context:
    cluster: {ctx}
    user: {ctx}
  name: {ctx}
current-context: {ctx}
users:
- name: {ctx}
  user:
    token: not-a-real-token
"""

FAKE_KIND = """#!/usr/bin/env bash
echo "kind $*" >> "$FAKE_LOG"
case "$1 $2" in
  "get clusters") printf '%s\\n' $FAKE_CLUSTERS; cat "$FAKE_DIR/created" 2>/dev/null ;;
  "get kubeconfig")
     name=""; while [ $# -gt 0 ]; do [ "$1" = --name ] && name="$2"; shift; done
     cat "$FAKE_DIR/kind-$name.kubeconfig" ;;
  "create cluster")
     out=""; while [ $# -gt 0 ]; do [ "$1" = --kubeconfig ] && out="$2"; shift; done
     cp "$FAKE_DIR/kind-factory-m10.kubeconfig" "$out"; echo factory-m10 >> "$FAKE_DIR/created" ;;
esac
exit 0
"""

FAKE_KUBECTL = """#!/usr/bin/env bash
echo "kubectl $*" >> "$FAKE_LOG"
for a in "$@"; do [ "$a" = config ] && exec "$REAL_KUBECTL" "$@"; done
exit 0
"""


@pytest.fixture
def env(tmp_path):
    home = tmp_path / "home"
    (home / ".kube").mkdir(parents=True)
    fake = tmp_path / "fake"
    bin_ = fake / "bin"
    bin_.mkdir(parents=True)
    for name, text in (("kind", FAKE_KIND), ("kubectl", FAKE_KUBECTL)):
        path = bin_ / name
        path.write_text(text)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    # what kind would say about each cluster on this machine
    for name, port in (("factory-m10", 41010), ("project-a", 41001), ("project-b", 41002)):
        (fake / f"kind-{name}.kubeconfig").write_text(
            KUBECONFIG.format(server=f"https://127.0.0.1:{port}", ctx=f"kind-{name}")
        )
    # the learner's own kubeconfig points at another project's cluster
    user_config = home / ".kube" / "config"
    user_config.write_text((fake / "kind-project-a.kubeconfig").read_text())
    scratch = tmp_path / "scratch"
    log = tmp_path / "calls.log"
    log.write_text("")
    values = {
        "HOME": str(home),
        "PATH": f"{bin_}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "LANG": "C.UTF-8",
        "TERM": "dumb",
        "FAKE_LOG": str(log),
        "FAKE_DIR": str(fake),
        "FAKE_CLUSTERS": "project-a project-b",
        "REAL_KUBECTL": REAL_KUBECTL,
        "M10_SCRATCH": str(scratch),
        "M10_SCRATCH_BASE": str(tmp_path),
        "M10_ONLY_CLUSTER": "1",
    }
    return {"env": values, "log": log, "scratch": scratch, "fake": fake, "user": user_config}


def run(env, script, *args, extra=None):
    values = {**env["env"], **(extra or {})}
    return subprocess.run(
        ["bash", str(CLUSTER / script), *args], env=values, capture_output=True, text=True
    )


def calls(env):
    return [line for line in env["log"].read_text().splitlines() if line]


def cluster_calls(env):
    """Calls that would reach a cluster or change one: everything but local config reads."""
    return [c for c in calls(env) if " config " not in f" {c} " and not c.startswith("kind get")]


def put_scratch_kubeconfig(env, ctx, port):
    env["scratch"].mkdir(parents=True, exist_ok=True)
    (env["scratch"] / "kubeconfig").write_text(
        KUBECONFIG.format(server=f"https://127.0.0.1:{port}", ctx=ctx)
    )


@pytest.mark.parametrize("script", ["verify.sh", "load.sh", "teardown.sh", "connect.sh"])
def test_a_scratch_kubeconfig_for_another_cluster_is_refused(env, script):
    env["env"]["FAKE_CLUSTERS"] = "project-a project-b factory-m10"
    put_scratch_kubeconfig(env, "kind-project-a", 41001)
    args = {"load.sh": ["start"], "connect.sh": ["https://github.com/owner/repo.git"]}
    done = run(env, script, *args.get(script, []))
    assert done.returncode != 0
    assert "refus" in (done.stdout + done.stderr).lower()
    assert cluster_calls(env) == []


def test_a_context_named_right_that_points_at_another_cluster_is_refused(env):
    env["env"]["FAKE_CLUSTERS"] = "project-a project-b factory-m10"
    put_scratch_kubeconfig(env, "kind-factory-m10", 41002)  # project-b's address
    done = run(env, "verify.sh")
    assert done.returncode != 0
    assert "refus" in (done.stdout + done.stderr).lower()
    assert cluster_calls(env) == []


def test_the_scratch_folder_may_not_be_the_users_kube_folder(env):
    env["env"]["FAKE_CLUSTERS"] = "project-a project-b factory-m10"
    done = run(env, "verify.sh", extra={"M10_SCRATCH": str(env["user"].parent)})
    assert done.returncode != 0
    assert cluster_calls(env) == []


def test_kubeconfig_and_cluster_name_from_the_environment_are_ignored(env):
    env["env"]["FAKE_CLUSTERS"] = "project-a project-b factory-m10"
    put_scratch_kubeconfig(env, "kind-factory-m10", 41010)
    extra = {
        "KUBECONFIG": str(env["user"]),
        "CLUSTER_NAME": "project-b",
        "M10_CLUSTER": "project-b",
        "KIND_CLUSTER_NAME": "project-b",
    }
    done = run(env, "verify.sh", extra=extra)
    for call in cluster_calls(env):
        assert call.startswith("kubectl --kubeconfig " + str(env["scratch"] / "kubeconfig"))
        assert "--context kind-factory-m10" in call
        assert "project-b" not in call and "project-a" not in call
    assert cluster_calls(env), done.stdout + done.stderr


def test_teardown_deletes_only_the_lab_cluster(env):
    env["env"]["FAKE_CLUSTERS"] = "project-a project-b factory-m10"
    put_scratch_kubeconfig(env, "kind-factory-m10", 41010)
    done = run(
        env, "teardown.sh", extra={"CLUSTER_NAME": "project-b", "KUBECONFIG": str(env["user"])}
    )
    assert done.returncode == 0, done.stdout + done.stderr
    deletes = [c for c in calls(env) if c.startswith("kind delete")]
    assert deletes == [
        f"kind delete cluster --name factory-m10 --kubeconfig {env['scratch'] / 'kubeconfig'}"
    ]
    assert env["user"].read_text() == (env["fake"] / "kind-project-a.kubeconfig").read_text()


def test_teardown_with_no_lab_cluster_deletes_nothing(env):
    done = run(env, "teardown.sh")
    assert done.returncode == 0
    assert not [c for c in calls(env) if c.startswith("kind delete")]


def test_create_makes_the_cluster_into_its_own_file_and_never_the_users(env):
    before = env["user"].read_text()
    done = run(env, "create.sh")
    creates = [c for c in calls(env) if c.startswith("kind create")]
    assert len(creates) == 1, done.stdout + done.stderr
    assert "--name factory-m10" in creates[0]
    assert f"--kubeconfig {env['scratch'] / 'kubeconfig'}" in creates[0]
    assert "--image kindest/node:" in creates[0] and "@sha256:" in creates[0]
    assert env["user"].read_text() == before
    for call in cluster_calls(env):
        if call.startswith("kubectl"):
            assert "--context kind-factory-m10" in call, call


def test_create_refuses_when_a_cluster_of_that_name_already_has_another_kubeconfig(env):
    env["env"]["FAKE_CLUSTERS"] = "project-a project-b factory-m10"
    put_scratch_kubeconfig(env, "kind-project-b", 41002)
    done = run(env, "create.sh")
    assert done.returncode != 0
    assert cluster_calls(env) == []


def test_no_script_changes_the_users_kubeconfig_or_context():
    for path in sorted(CLUSTER.glob("*.sh")):
        lines = path.read_text().splitlines()
        text = "\n".join(line.split("#", 1)[0] for line in lines)  # code, not comments
        for word in (
            "use-context",
            "set-context",
            "$HOME/.kube",
            "export kubeconfig",
            "KUBECONFIG=~",
        ):
            assert word not in text, (path.name, word)


def commands(line):
    """The first word of each command on a line of shell: after ; | && || $( ( and at the start."""
    import re

    code = line.split("#", 1)[0]
    for segment in re.split(r"\$\(|;|\|\||&&|\||\(|\bthen\b|\bdo\b|\belse\b|!", code):
        words = segment.split()
        while words and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=\S*", words[0]):
            words = words[1:]  # VAR=value before a command
        if words:
            yield words[0].strip("\"'")


def test_every_kubectl_and_kind_call_goes_through_the_guarded_helpers():
    found = []
    for path in sorted(CLUSTER.glob("*.sh")):
        if path.name == "lib.sh":
            continue
        for number, line in enumerate(path.read_text().splitlines(), 1):
            for command in commands(line):
                if command in ("kubectl", "kind", "command", "exec", "env", "xargs"):
                    found.append(f"{path.name}:{number}: {command}")
    assert found == []


def test_the_command_finder_sees_a_hidden_call():
    assert "kubectl" in list(commands('x="$(kubectl get pods)"'))
    assert "kind" in list(commands("true && kind delete cluster --name other"))
    assert "kubectl" in list(commands("KUBECONFIG=x kubectl get pods"))
    assert "kind" not in list(commands('echo "the kind cluster"'))


# --- Minor 13: the scripts chmod the scratch folder, so only a folder of their own ---


def mode_of(path):
    return stat.S_IMODE(path.stat().st_mode)


@pytest.mark.parametrize("script", ["create.sh", "verify.sh", "load.sh", "teardown.sh"])
def test_a_scratch_folder_outside_the_expected_base_is_refused_and_left_alone(
    env, tmp_path, script
):
    elsewhere = tmp_path / "shared"
    elsewhere.mkdir()
    elsewhere.chmod(0o755)
    base = tmp_path / "base"
    base.mkdir()
    extra = {"M10_SCRATCH": str(elsewhere), "M10_SCRATCH_BASE": str(base)}
    args = ["start"] if script == "load.sh" else []
    done = run(env, script, *args, extra=extra)
    assert done.returncode != 0
    assert "refus" in (done.stdout + done.stderr).lower()
    assert mode_of(elsewhere) == 0o755
    assert cluster_calls(env) == []


def test_the_users_home_and_the_root_folder_are_never_the_scratch_folder(env):
    home = Path(env["env"]["HOME"])
    home.chmod(0o755)
    # even when the base is the parent of HOME, so that HOME looks like it is "under" it
    done = run(
        env, "create.sh", extra={"M10_SCRATCH": str(home), "M10_SCRATCH_BASE": str(home.parent)}
    )
    assert done.returncode != 0 and "refus" in (done.stdout + done.stderr).lower()
    assert mode_of(home) == 0o755
    done = run(env, "create.sh", extra={"M10_SCRATCH": "/", "M10_SCRATCH_BASE": "/"})
    assert done.returncode != 0 and "refus" in (done.stdout + done.stderr).lower()
    assert cluster_calls(env) == []


def test_the_base_itself_and_a_path_that_climbs_out_of_it_are_refused(env, tmp_path):
    base = tmp_path / "base"
    (base / "inner").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    outside.chmod(0o755)
    for scratch in (base, f"{base}/inner/../../outside", f"{base}/"):
        done = run(
            env, "create.sh", extra={"M10_SCRATCH": str(scratch), "M10_SCRATCH_BASE": str(base)}
        )
        assert done.returncode != 0, scratch
    assert mode_of(outside) == 0o755


def test_a_link_inside_the_base_that_points_outside_it_is_refused(env, tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    outside.chmod(0o755)
    (base / "m10").symlink_to(outside)
    done = run(
        env, "create.sh", extra={"M10_SCRATCH": str(base / "m10"), "M10_SCRATCH_BASE": str(base)}
    )
    assert done.returncode != 0 and "refus" in (done.stdout + done.stderr).lower()
    assert mode_of(outside) == 0o755


def test_a_folder_under_the_base_is_created_and_made_private(env, tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    scratch = base / "lab" / "m10-scratch"
    done = run(env, "create.sh", extra={"M10_SCRATCH": str(scratch), "M10_SCRATCH_BASE": str(base)})
    assert done.returncode == 0, done.stdout + done.stderr
    assert mode_of(scratch) == 0o700


def test_the_default_scratch_folder_is_under_the_default_base(env):
    values = {k: v for k, v in env["env"].items() if k not in ("M10_SCRATCH", "M10_SCRATCH_BASE")}
    done = subprocess.run(
        ["bash", str(CLUSTER / "create.sh")], env=values, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stdout + done.stderr
    default = Path(values["HOME"]) / "factory" / "m10-scratch"
    assert mode_of(default) == 0o700
