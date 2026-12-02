#!/usr/bin/env bash
# watcher-kubeconfig.sh: write the rollout watcher's own kubeconfig, with a token for the
# read-only ServiceAccount rollout-watcher that expires after two hours. Run it again for a new
# token. The token is written to the file only, never printed.
#
#   cluster/watcher-kubeconfig.sh      -> $M10_SCRATCH/watcher.kubeconfig (mode 600)

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$HERE/lib.sh"

need kind kubectl
guard

server="$(kind_server)"
ca="$(k config view --raw --minify -o jsonpath='{.clusters[0].cluster.certificate-authority-data}')"
[ -n "$ca" ] || die "could not read the cluster's CA from $LAB_KUBECONFIG"
umask 077
token="$(k -n courseflow create token rollout-watcher --duration=2h)"
[ -n "$token" ] || die "could not get a token for the rollout-watcher ServiceAccount"
cat >"$LAB_WATCHER_KUBECONFIG.part" <<YAML
apiVersion: v1
kind: Config
clusters:
- name: $LAB_WATCHER_CONTEXT
  cluster:
    server: $server
    certificate-authority-data: $ca
users:
- name: rollout-watcher
  user:
    token: $token
contexts:
- name: $LAB_WATCHER_CONTEXT
  context:
    cluster: $LAB_WATCHER_CONTEXT
    user: rollout-watcher
    namespace: courseflow
current-context: $LAB_WATCHER_CONTEXT
YAML
unset token
mv "$LAB_WATCHER_KUBECONFIG.part" "$LAB_WATCHER_KUBECONFIG"
chmod 600 "$LAB_WATCHER_KUBECONFIG"
echo "watcher-kubeconfig: wrote $LAB_WATCHER_KUBECONFIG (context $LAB_WATCHER_CONTEXT, token valid for 2h)"
