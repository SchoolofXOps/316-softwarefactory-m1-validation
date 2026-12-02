"""The GitOps folder and the cluster's own manifests, read the way the cluster will read them.

`kubectl kustomize` renders the folder offline (no cluster needed), so these tests check what
Argo CD will apply, not what the files look like.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
KUBECTL = shutil.which("kubectl")
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")


def render(folder):
    if KUBECTL is None:
        pytest.skip("kubectl is not installed")
    done = subprocess.run(
        [KUBECTL, "kustomize", str(folder)], capture_output=True, text=True, check=True
    )
    return list(yaml.safe_load_all(done.stdout))


def by_kind(docs, kind):
    return [d for d in docs if d and d.get("kind") == kind]


@pytest.fixture(scope="module")
def app():
    return render(ROOT / "deploy" / "courseflow")


def versions():
    found = {}
    for line in (ROOT / "cluster" / "versions.env").read_text().splitlines():
        if line and not line.startswith("#"):
            key, _, value = line.partition("=")
            found[key] = value
    return found


def test_the_app_is_a_rollout_a_service_and_an_analysis_template_and_nothing_else(app):
    assert sorted(d["kind"] for d in app) == ["AnalysisTemplate", "Rollout", "Service"]
    assert all(d["metadata"]["namespace"] == "courseflow" for d in app)
    assert not by_kind(app, "Deployment")


def test_the_image_is_named_by_digest(app):
    (rollout,) = by_kind(app, "Rollout")
    (container,) = rollout["spec"]["template"]["spec"]["containers"]
    assert container["image"].startswith("ghcr.io/")
    assert DIGEST.search(container["image"]), container["image"]


def test_the_canary_runs_the_success_rate_analysis_on_the_new_pods_before_it_grows(app):
    (rollout,) = by_kind(app, "Rollout")
    steps = rollout["spec"]["strategy"]["canary"]["steps"]
    first_weight = next(i for i, s in enumerate(steps) if "setWeight" in s)
    analysis = next(i for i, s in enumerate(steps) if "analysis" in s)
    assert first_weight < analysis
    assert steps[first_weight]["setWeight"] <= 25
    later = [s["setWeight"] for s in steps[analysis:] if "setWeight" in s]
    assert later and min(later) > steps[first_weight]["setWeight"]
    templates = steps[analysis]["analysis"]["templates"]
    assert templates == [{"templateName": "success-rate"}]
    args = {a["name"]: a for a in steps[analysis]["analysis"]["args"]}
    assert args["canary-hash"]["valueFrom"] == {"podTemplateHashValue": "Latest"}


def test_the_analysis_measures_only_the_canary_pods_and_fails_below_the_threshold(app):
    (template,) = by_kind(app, "AnalysisTemplate")
    (metric,) = template["spec"]["metrics"]
    query = metric["provider"]["prometheus"]["query"]
    assert 'rollouts_pod_template_hash="{{args.canary-hash}}"' in query
    assert 'status!~"5.."' in query  # success = answers that are not 5xx
    assert metric["provider"]["prometheus"]["address"].startswith("http://prometheus.monitoring")
    assert "0.95" in metric["successCondition"] and "0.95" in metric["failureCondition"]
    # no data is neither a pass nor a fail: the rollout pauses and a person looks
    assert "len(result) > 0" in metric["successCondition"]
    assert "len(result) > 0" in metric["failureCondition"]
    assert metric["failureLimit"] == 0
    assert int(metric["count"]) >= 3


def test_the_pods_are_scraped_run_as_non_root_and_have_limits(app):
    (rollout,) = by_kind(app, "Rollout")
    pod = rollout["spec"]["template"]
    assert pod["metadata"]["annotations"]["prometheus.io/scrape"] == "true"
    spec = pod["spec"]
    (container,) = spec["containers"]
    assert spec["securityContext"]["runAsNonRoot"] is True
    assert container["securityContext"]["allowPrivilegeEscalation"] is False
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert container["resources"]["limits"]["memory"]
    assert container["readinessProbe"]["httpGet"]["path"] == "/healthz"
    assert spec["automountServiceAccountToken"] is False


def test_the_service_selects_the_app_pods(app):
    (service,) = by_kind(app, "Service")
    (rollout,) = by_kind(app, "Rollout")
    assert service["spec"]["selector"] == rollout["spec"]["selector"]["matchLabels"]


def test_the_argo_cd_application_points_at_the_folder_and_syncs_by_itself():
    app = yaml.safe_load((ROOT / "deploy" / "argocd" / "application.yaml").read_text())
    source = app["spec"]["source"]
    assert source["path"] == "deploy/courseflow"
    assert source["repoURL"] == "https://github.com/OWNER/REPO.git"
    assert source["targetRevision"] == "main"
    assert app["spec"]["syncPolicy"]["automated"] == {"prune": True, "selfHeal": True}
    assert app["spec"]["destination"]["namespace"] == "courseflow"


def test_every_image_and_manifest_in_the_pinned_list_has_a_digest():
    pins = versions()
    images = {k: v for k, v in pins.items() if k.endswith("_IMAGE")}
    assert {
        "KIND_NODE_IMAGE",
        "ARGOCD_IMAGE",
        "REDIS_IMAGE",
        "ROLLOUTS_IMAGE",
        "PROMETHEUS_IMAGE",
        "LOAD_IMAGE",
    } <= set(images)
    for key, value in images.items():
        assert DIGEST.search(value), key
    for key in ("ARGOCD_MANIFEST_SHA256", "ROLLOUTS_MANIFEST_SHA256"):
        assert re.fullmatch(r"[0-9a-f]{64}", pins[key]), key
    for key in ("ARGOCD_MANIFEST_URL", "ROLLOUTS_MANIFEST_URL"):
        assert pins[key].startswith("https://") and "/v" in pins[key], key


def test_the_watcher_role_can_only_read():
    docs = list(yaml.safe_load_all((ROOT / "cluster" / "watcher-rbac.yaml").read_text()))
    roles = by_kind(docs, "Role") + by_kind(docs, "ClusterRole")
    assert roles and not by_kind(docs, "ClusterRole")
    for role in roles:
        for rule in role["rules"]:
            assert set(rule["verbs"]) <= {"get", "list", "watch"}, rule
            assert "*" not in rule.get("resources", []) and "*" not in rule.get("apiGroups", [])
            assert "secrets" not in rule.get("resources", [])
    bindings = by_kind(docs, "RoleBinding") + by_kind(docs, "ClusterRoleBinding")
    assert bindings and not by_kind(docs, "ClusterRoleBinding")
    for binding in bindings:
        assert binding["subjects"] == [
            {"kind": "ServiceAccount", "name": "rollout-watcher", "namespace": "courseflow"}
        ]


def test_prometheus_reads_only_the_app_namespace():
    docs = list(yaml.safe_load_all((ROOT / "cluster" / "prometheus.yaml").read_text()))
    assert not by_kind(docs, "ClusterRole") and not by_kind(docs, "ClusterRoleBinding")
    config = next(d for d in by_kind(docs, "ConfigMap") if d["metadata"]["name"] == "prometheus")
    prom = yaml.safe_load(config["data"]["prometheus.yml"])
    (job,) = prom["scrape_configs"]
    (sd,) = job["kubernetes_sd_configs"]
    assert sd["namespaces"]["names"] == ["courseflow"]
    targets = [r.get("target_label") for r in job["relabel_configs"]]
    assert "rollouts_pod_template_hash" in targets


def test_the_application_uses_a_project_that_allows_only_this_repo_namespace_and_kinds():
    """The core install has no API server, so there is no `default` project. A narrow one is
    better anyway: Argo CD may apply only a Rollout, a Service and an AnalysisTemplate, only in
    courseflow, only from this repository, and nothing cluster-wide."""
    app = yaml.safe_load((ROOT / "deploy" / "argocd" / "application.yaml").read_text())
    project = yaml.safe_load((ROOT / "deploy" / "argocd" / "project.yaml").read_text())
    assert project["kind"] == "AppProject"
    assert app["spec"]["project"] == project["metadata"]["name"] == "courseflow"
    spec = project["spec"]
    assert spec["sourceRepos"] == [app["spec"]["source"]["repoURL"]]
    assert spec["destinations"] == [
        {"server": "https://kubernetes.default.svc", "namespace": "courseflow"}
    ]
    assert spec["clusterResourceWhitelist"] == []
    allowed = {(r["group"], r["kind"]) for r in spec["namespaceResourceWhitelist"]}
    assert allowed == {
        ("argoproj.io", "Rollout"),
        ("argoproj.io", "AnalysisTemplate"),
        ("", "Service"),
    }
    assert "CreateNamespace=true" not in app["spec"]["syncPolicy"].get("syncOptions", [])


def test_connect_fills_in_the_same_url_in_the_application_and_the_project():
    text = (ROOT / "cluster" / "connect.sh").read_text()
    assert "project.yaml" in text and "application.yaml" in text


# --- Security fix 2: Pod Security admission, and no analysis provider that runs code ---
#
# The AppProject limits which KINDS Argo CD applies. It does not look inside a Rollout's pod
# template, and an AnalysisTemplate can ask the Rollouts controller (not Argo CD) to start a Job
# or to send an HTTP request. So the namespaces enforce the `restricted` Pod Security level, and
# the only analysis provider allowed in deploy/ is `prometheus`.

PSA = "pod-security.kubernetes.io/"
ALLOWED_VOLUMES = {
    "configMap",
    "csi",
    "downwardAPI",
    "emptyDir",
    "ephemeral",
    "persistentVolumeClaim",
    "projected",
    "secret",
}


def namespaces():
    docs = list(yaml.safe_load_all((ROOT / "cluster" / "namespaces.yaml").read_text()))
    return {d["metadata"]["name"]: d for d in docs if d and d.get("kind") == "Namespace"}


def restricted_problems(pod_spec):
    """What the `restricted` Pod Security level would refuse in a pod spec (the checks that
    matter here; the namespace labels make the API server enforce the full list)."""
    problems = []
    for key in ("hostNetwork", "hostPID", "hostIPC"):
        if pod_spec.get(key):
            problems.append(key)
    for volume in pod_spec.get("volumes", []):
        kinds = set(volume) - {"name"}
        if not kinds <= ALLOWED_VOLUMES:
            problems.append(f"volume {volume['name']}: {sorted(kinds - ALLOWED_VOLUMES)}")
    pod_sc = pod_spec.get("securityContext", {})
    for container in [*pod_spec.get("containers", []), *pod_spec.get("initContainers", [])]:
        sc = container.get("securityContext", {})
        name = container["name"]
        if sc.get("privileged"):
            problems.append(f"{name}: privileged")
        if sc.get("allowPrivilegeEscalation") is not False:
            problems.append(f"{name}: allowPrivilegeEscalation is not false")
        if (sc.get("capabilities") or {}).get("drop") != ["ALL"]:
            problems.append(f"{name}: capabilities are not dropped")
        if (sc.get("runAsNonRoot", pod_sc.get("runAsNonRoot"))) is not True:
            problems.append(f"{name}: runAsNonRoot is not true")
        profile = (sc.get("seccompProfile") or pod_sc.get("seccompProfile") or {}).get("type")
        if profile not in ("RuntimeDefault", "Localhost"):
            problems.append(f"{name}: no seccomp profile")
    return problems


def load_deployment():
    text = (ROOT / "cluster" / "load.sh").read_text()
    body = re.search(r"<<YAML\n(.*?)\nYAML\n", text, re.S).group(1)
    return yaml.safe_load(re.sub(r"\$\([^)]*\)", "x", body))  # a shell substitution is no YAML


def test_courseflow_and_load_namespaces_enforce_the_restricted_pod_security_level():
    found = namespaces()
    assert {"courseflow", "load"} <= set(found)
    for name in ("courseflow", "load"):
        labels = found[name]["metadata"]["labels"]
        for mode in ("enforce", "warn", "audit"):
            assert labels[PSA + mode] == "restricted", (name, mode)


def test_the_scripts_create_those_namespaces_from_that_file_not_unlabelled():
    create = (ROOT / "cluster" / "create.sh").read_text()
    load = (ROOT / "cluster" / "load.sh").read_text()
    assert "namespaces.yaml" in create and "namespaces.yaml" in load
    assert "create namespace load" not in load
    loop = re.search(r"for ns in ([^;]+); do", create).group(1).split()
    assert "courseflow" not in loop and "load" not in loop


def test_the_pods_this_lab_runs_comply_with_the_restricted_level():
    (rollout,) = by_kind(render(ROOT / "deploy" / "courseflow"), "Rollout")
    assert restricted_problems(rollout["spec"]["template"]["spec"]) == []
    assert restricted_problems(load_deployment()["spec"]["template"]["spec"]) == []


def test_the_restricted_check_itself_sees_a_privileged_or_host_pod():
    bad = {
        "hostPID": True,
        "volumes": [{"name": "root", "hostPath": {"path": "/"}}],
        "containers": [{"name": "c", "securityContext": {"privileged": True}}],
    }
    found = " ".join(restricted_problems(bad))
    for word in ("hostPID", "hostPath", "privileged", "allowPrivilegeEscalation", "seccomp"):
        assert word in found


def analysis_templates():
    found = []
    for path in sorted((ROOT / "deploy").rglob("*.y*ml")):
        for doc in yaml.safe_load_all(path.read_text()):
            if doc and doc.get("kind") in ("AnalysisTemplate", "ClusterAnalysisTemplate"):
                found.append((str(path.relative_to(ROOT)), doc))
    return found


def providers_used(template):
    return [set(m.get("provider", {})) for m in template["spec"].get("metrics", [])]


def test_every_analysis_template_uses_the_prometheus_provider_and_no_other():
    """`job:` makes the Rollouts controller create a Job with any pod spec; `web:` makes it send
    an HTTP request to any address. Neither is checked by the AppProject's kind list."""
    found = analysis_templates()
    assert found, "no AnalysisTemplate under deploy/"
    for path, template in found:
        assert template["spec"]["metrics"], path
        assert providers_used(template) == [{"prometheus"}] * len(template["spec"]["metrics"]), path


@pytest.mark.parametrize("provider", ["job", "web", "kayenta", "datadog", "wavefront"])
def test_the_provider_check_sees_a_template_that_adds_another_provider(provider):
    template = {
        "spec": {
            "metrics": [
                {"name": "a", "provider": {"prometheus": {}}},
                {"name": "b", "provider": {provider: {}}},
            ]
        }
    }
    assert providers_used(template) != [{"prometheus"}, {"prometheus"}]


def test_every_emptydir_has_a_size_limit():
    """A release that fills its scratch space would otherwise fill the node's disk."""
    (rollout,) = by_kind(render(ROOT / "deploy" / "courseflow"), "Rollout")
    volumes = rollout["spec"]["template"]["spec"]["volumes"]
    empty = [v for v in volumes if "emptyDir" in v]
    assert {v["name"] for v in empty} == {"data", "tmp"}
    for v in empty:
        assert re.fullmatch(r"[1-9][0-9]*Mi", v["emptyDir"]["sizeLimit"]), v
    for v in load_deployment()["spec"]["template"]["spec"].get("volumes", []):
        assert "emptyDir" not in v or "sizeLimit" in v["emptyDir"]


def test_the_project_does_not_claim_more_than_argo_cd_enforces():
    text = (ROOT / "deploy" / "argocd" / "project.yaml").read_text()
    # the old claim: anything slipped into the folder is refused at sync. Only other KINDS are.
    assert "slips anything else" not in text
    assert "refused at sync" not in text.replace(
        "any other kind in deploy/courseflow is refused at sync", ""
    )
    comment = " ".join(
        line.lstrip("# ") for line in text.splitlines() if line.startswith("#")
    ).lower()
    assert "pod security" in comment and "not" in comment
