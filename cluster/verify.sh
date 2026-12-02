#!/usr/bin/env bash
# verify.sh: check the lab cluster, one line per check, and exit non-zero if any check failed.
#
#   cluster/verify.sh
#
# It also proves the watcher's identity is read-only: it asks the API server whether that
# identity may patch the rollout, and then tries a real patch, which must be refused.

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$HERE/lib.sh"

need kind kubectl
guard

failed=0
check() { # check NAME COMMAND...: prints ok or FAIL
  local name="$1"
  shift
  if "$@" >/dev/null 2>&1; then
    printf 'ok    %s\n' "$name"
  else
    printf 'FAIL  %s\n' "$name"
    failed=$((failed + 1))
  fi
}
available() { # available NAMESPACE KIND/NAME
  [ "$(k -n "$1" get "$2" -o jsonpath='{.status.readyReplicas}')" -ge 1 ] 2>/dev/null
}
answers_no() { [ "$("$@" 2>/dev/null)" = "no" ]; }
refused() { # the API server must answer Forbidden, not just fail
  local out
  if out="$("$@" 2>&1)"; then return 1; fi
  printf '%s\n' "$out" | grep -qi "forbidden"
}

printf 'context %s, kubeconfig %s\n' "$LAB_CONTEXT" "$LAB_KUBECONFIG"
check "node Ready" k wait --for=condition=Ready node --all --timeout=10s
check "Argo CD application controller" available argocd statefulset/argocd-application-controller
check "Argo CD repo server" available argocd deployment/argocd-repo-server
check "Argo Rollouts controller" available argo-rollouts deployment/argo-rollouts
check "Prometheus" available monitoring deployment/prometheus
check "Rollout and AnalysisTemplate kinds known" k get crd rollouts.argoproj.io analysistemplates.argoproj.io
check "Argo CD Application kind known" k get crd applications.argoproj.io

if [ -f "$LAB_WATCHER_KUBECONFIG" ]; then
  check "watcher can read rollouts" kw -n courseflow get rollouts
  check "watcher may not patch a rollout (can-i)" answers_no kw -n courseflow auth can-i patch rollouts
  check "watcher may not delete a pod (can-i)" answers_no kw -n courseflow auth can-i delete pods
  check "watcher may not create anything in argocd (can-i)" answers_no kw -n argocd auth can-i create applications
  check "watcher's real create of a ConfigMap is refused (Forbidden)" refused \
    kw -n courseflow create configmap watcher-write-probe --from-literal=a=b
  if k -n courseflow get rollout courseflow >/dev/null 2>&1; then
    check "watcher's real patch of the rollout is refused (Forbidden)" refused \
      kw -n courseflow patch rollout courseflow --type merge -p '{"spec":{"paused":true}}'
  else
    printf 'skip  watcher patch of the rollout (no rollout yet; run verify again after the sync)\n'
  fi
else
  printf 'FAIL  watcher kubeconfig missing: run cluster/watcher-kubeconfig.sh\n'
  failed=$((failed + 1))
fi

if k -n argocd get application courseflow >/dev/null 2>&1; then
  printf 'app   Argo CD: %s, %s, revision %s\n' \
    "$(k -n argocd get application courseflow -o jsonpath='{.status.sync.status}')" \
    "$(k -n argocd get application courseflow -o jsonpath='{.status.health.status}')" \
    "$(k -n argocd get application courseflow -o jsonpath='{.status.sync.revision}' | cut -c1-7)"
fi

if [ "$failed" -gt 0 ]; then
  echo "verify: $failed check(s) failed"
  exit 1
fi
echo "verify: all checks passed"
