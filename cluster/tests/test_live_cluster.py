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
