"""Live checks against the lab cluster. They skip when there is no lab cluster.

The point of this file: the rollout watcher's identity is refused when it tries to write. The
API server answers Forbidden to a patch, a delete and a create. Each command names the watcher's
own kubeconfig and context; nothing here uses the admin kubeconfig to write.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRATCH = Path(os.environ.get("M10_SCRATCH", Path.home() / "factory" / "m10-scratch"))
WATCHER = SCRATCH / "watcher.kubeconfig"
KUBECTL = shutil.which("kubectl")
PROMETHEUS_ADMIN = (
    "/api/v1/namespaces/monitoring/services/prometheus:web/proxy/api/v1/admin/tsdb/snapshot"
)

pytestmark = pytest.mark.skipif(
    KUBECTL is None or not WATCHER.exists(), reason="no lab cluster (run cluster/create.sh)"
)


def kw(*args):
    return subprocess.run(
        [KUBECTL, "--kubeconfig", str(WATCHER), "--context", "factory-m10-watcher", *args],
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_the_watcher_can_read_the_rollout_kinds():
    done = kw("-n", "courseflow", "get", "rollouts,analysisruns,pods")
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize(
    "args",
    [
        [
            "-n",
            "courseflow",
            "patch",
            "rollout",
            "courseflow",
            "--type",
            "merge",
            "-p",
            '{"spec":{"paused":true}}',
        ],
        [
            "-n",
            "courseflow",
            "patch",
            "rollout",
            "courseflow",
            "--subresource",
            "status",
            "--type",
            "merge",
            "-p",
            '{"status":{"abort":true}}',
        ],
        ["-n", "courseflow", "delete", "pods", "--all", "--wait=false"],
        ["-n", "courseflow", "scale", "rollout", "courseflow", "--replicas", "0"],
        [
            "-n",
            "argocd",
            "patch",
            "application",
            "courseflow",
            "--type",
            "merge",
            "-p",
            '{"spec":{"source":{"targetRevision":"other"}}}',
        ],
        ["-n", "courseflow", "create", "configmap", "watcher-was-here"],
        ["-n", "courseflow", "get", "secrets"],
        ["create", "--raw", PROMETHEUS_ADMIN, "-f", "/dev/null"],
    ],
    ids=[
        "promote-or-pause",
        "abort",
        "delete-pods",
        "scale",
        "retarget-argo",
        "create",
        "secrets",
        "post-to-prometheus",
    ],
)
def test_a_write_or_a_secret_read_by_the_watcher_is_forbidden(args):
    done = kw(*args)
    assert done.returncode != 0
    assert "forbidden" in done.stderr.lower(), done.stderr


def test_the_watcher_refuses_to_run_with_the_admin_identity():
    admin = SCRATCH / "kubeconfig"
    root = Path(__file__).resolve().parents[2]
    done = subprocess.run(
        [
            "python3",
            "-I",
            str(root / "factory" / "rollout_watcher.py"),
            "--kubeconfig",
            str(admin),
            "--context",
            "kind-factory-m10",
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 2
    assert "refusing: this identity can write" in done.stderr


# --- Pod Security: the namespaces of the lab refuse a pod that asks for the host ---
#
# These use the lab's admin kubeconfig with --dry-run=server: the API server runs admission (the
# Pod Security check included) and stores nothing. The context is named, never the current one.

ADMIN = SCRATCH / "kubeconfig"
ROOT = Path(__file__).resolve().parents[2]


def admin(*args, stdin=None):
    return subprocess.run(
        [KUBECTL, "--kubeconfig", str(ADMIN), "--context", "kind-factory-m10", *args],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=60,
    )


PRIVILEGED_POD = """\
apiVersion: v1
kind: Pod
metadata: {name: not-allowed}
spec:
  hostPID: true
  containers:
    - name: c
      image: registry.invalid/x@sha256:0000000000000000000000000000000000000000000000000000000000000000
      securityContext: {privileged: true}
  volumes: []
"""


@pytest.mark.skipif(not ADMIN.exists(), reason="no admin kubeconfig for the lab cluster")
@pytest.mark.parametrize("namespace", ["courseflow", "load"])
def test_a_privileged_host_pod_is_refused_by_pod_security_admission(namespace):
    done = admin("-n", namespace, "create", "--dry-run=server", "-f", "-", stdin=PRIVILEGED_POD)
    assert done.returncode != 0, done.stdout
    assert "violates podsecurity" in done.stderr.lower(), done.stderr


@pytest.mark.skipif(not ADMIN.exists(), reason="no admin kubeconfig for the lab cluster")
def test_the_apps_own_pod_template_is_admitted_in_courseflow():
    import yaml

    rendered = subprocess.run(
        [KUBECTL, "kustomize", str(ROOT / "deploy" / "courseflow")],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    (rollout,) = [
        d for d in yaml.safe_load_all(rendered) if d and d.get("kind") == "Rollout"
    ]
    template = rollout["spec"]["template"]
    pod = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": "app-pod-admission-check", "labels": template["metadata"]["labels"]},
        "spec": template["spec"],
    }
    done = admin(
        "-n", "courseflow", "create", "--dry-run=server", "-f", "-", stdin=yaml.safe_dump(pod)
    )
    assert done.returncode == 0, done.stderr
    assert "podsecurity" not in done.stderr.lower(), done.stderr  # no warning either
