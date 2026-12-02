#!/usr/bin/env bash
# create.sh: create the lab cluster factory-m10 and install Argo CD, Argo Rollouts, Prometheus
# and the read-only identity of the rollout watcher. Safe to run again: it reuses the cluster
# and re-applies the same pinned manifests.
#
#   cluster/create.sh
#
# Writes only into the scratch folder (M10_SCRATCH, default ~/factory/m10-scratch):
#   kubeconfig           the admin kubeconfig of the lab cluster (yours is never changed)
#   watcher.kubeconfig   the watcher's read-only kubeconfig (cluster/watcher-kubeconfig.sh)
#   vendor/, rendered/   the downloaded, hash-checked install manifests and what was applied
# M10_ONLY_CLUSTER=1 creates the cluster and stops before installing anything.

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$HERE/lib.sh"

need kind kubectl curl
check_scratch

if lab_cluster_exists; then
  if [ ! -f "$LAB_KUBECONFIG" ]; then
    lab_kind_kubeconfig >"$LAB_KUBECONFIG"
  fi
  echo "create: the cluster $LAB_CLUSTER exists; reusing it"
else
  if [ -f "$LAB_KUBECONFIG" ]; then
    mv "$LAB_KUBECONFIG" "$LAB_KUBECONFIG.old"
    echo "create: an old lab kubeconfig was moved to $LAB_KUBECONFIG.old"
  fi
  echo "create: creating the kind cluster $LAB_CLUSTER (one node)"
  lab_kind_create
fi
chmod 600 "$LAB_KUBECONFIG"
guard
echo "create: using context $LAB_CONTEXT from $LAB_KUBECONFIG"

if [ "${M10_ONLY_CLUSTER:-0}" = 1 ]; then
  echo "create: M10_ONLY_CLUSTER=1, nothing installed"
  exit 0
fi

vendor="$LAB_SCRATCH/vendor"
rendered="$LAB_SCRATCH/rendered"
mkdir -p "$vendor" "$rendered/argocd" "$rendered/rollouts" "$rendered/prometheus"

fetch_verified "$ARGOCD_MANIFEST_URL" "$ARGOCD_MANIFEST_SHA256" "$vendor/argocd-core-install.yaml"
fetch_verified "$ROLLOUTS_MANIFEST_URL" "$ROLLOUTS_MANIFEST_SHA256" "$vendor/rollouts-install.yaml"
echo "create: install manifests match the pinned sha256"

# Argo CD core: images by digest, and a 60-second poll of the repository instead of three minutes.
cp "$vendor/argocd-core-install.yaml" "$rendered/argocd/core-install.yaml"
{
  printf 'apiVersion: kustomize.config.k8s.io/v1beta1\nkind: Kustomization\nnamespace: argocd\n'
  printf 'resources:\n  - core-install.yaml\n'
  printf 'patches:\n  - target:\n      kind: ConfigMap\n      name: argocd-cm\n'
  printf '    patch: |-\n      - op: add\n        path: /data\n        value:\n'
  printf '          timeout.reconciliation: 60s\n'
  printf 'images:\n'
  image_entry "$ARGOCD_IMAGE"
  image_entry "$REDIS_IMAGE"
} >"$rendered/argocd/kustomization.yaml"

cp "$vendor/rollouts-install.yaml" "$rendered/rollouts/install.yaml"
{
  printf 'apiVersion: kustomize.config.k8s.io/v1beta1\nkind: Kustomization\nnamespace: argo-rollouts\n'
  printf 'resources:\n  - install.yaml\nimages:\n'
  image_entry "$ROLLOUTS_IMAGE"
} >"$rendered/rollouts/kustomization.yaml"

cp "$HERE/prometheus.yaml" "$rendered/prometheus/prometheus.yaml"
{
  printf 'apiVersion: kustomize.config.k8s.io/v1beta1\nkind: Kustomization\n'
  printf 'resources:\n  - prometheus.yaml\nimages:\n'
  printf '  - name: prometheus\n    newName: %s\n    digest: %s\n' \
    "$(ref="${PROMETHEUS_IMAGE%@*}" && echo "${ref%:*}")" "${PROMETHEUS_IMAGE##*@}"
} >"$rendered/prometheus/kustomization.yaml"

for ns in argocd argo-rollouts monitoring; do
  k create namespace "$ns" --dry-run=client -o yaml | k apply -f - >/dev/null
done
# courseflow and load enforce the restricted Pod Security level (see namespaces.yaml).
k apply -f "$HERE/namespaces.yaml" >/dev/null

echo "create: installing Argo CD $ARGOCD_VERSION (core)"
k apply --server-side --force-conflicts -k "$rendered/argocd" >/dev/null
echo "create: installing Argo Rollouts $ROLLOUTS_VERSION"
k apply --server-side --force-conflicts -k "$rendered/rollouts" >/dev/null
echo "create: installing Prometheus"
k apply --server-side --force-conflicts -k "$rendered/prometheus" >/dev/null
echo "create: creating the rollout watcher's read-only identity"
k apply -f "$HERE/watcher-rbac.yaml" >/dev/null

echo "create: waiting for the controllers (up to five minutes)"
k -n argocd rollout status statefulset/argocd-application-controller --timeout=300s
k -n argocd rollout status deployment/argocd-repo-server --timeout=300s
k -n argocd rollout status deployment/argocd-redis --timeout=300s
k -n argo-rollouts rollout status deployment/argo-rollouts --timeout=300s
k -n monitoring rollout status deployment/prometheus --timeout=300s

"$HERE/watcher-kubeconfig.sh"
echo "create: done. Next: cluster/verify.sh"
