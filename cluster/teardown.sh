#!/usr/bin/env bash
# teardown.sh: delete the lab cluster factory-m10 and the files the lab wrote in its scratch
# folder. Nothing else: no other cluster, no other kubeconfig, no image on your machine.
#
#   cluster/teardown.sh

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$HERE/lib.sh"

need kind kubectl
check_scratch

if lab_cluster_exists; then
  if [ -f "$LAB_KUBECONFIG" ]; then
    # A lab kubeconfig that names another cluster means something is wrong: stop and look.
    guard
  fi
  echo "teardown: deleting the kind cluster $LAB_CLUSTER"
  lab_kind_delete
else
  echo "teardown: there is no kind cluster named $LAB_CLUSTER; nothing to delete"
fi

scratch="${LAB_SCRATCH:?}"
rm -f "$scratch/kubeconfig" "$scratch/kubeconfig.old" "$scratch/watcher.kubeconfig" \
  "$scratch/watcher.kubeconfig.part"
rm -rf "$scratch/rendered" "$scratch/vendor"
echo "teardown: removed the lab kubeconfigs and manifests from $scratch"
