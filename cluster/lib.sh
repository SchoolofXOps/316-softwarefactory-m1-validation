# shellcheck shell=bash
# lib.sh: sourced by every script in cluster/. It is the only file that calls kind or kubectl.
#
# The lab uses ONE kind cluster, named factory-m10, through ITS OWN kubeconfig file in the lab's
# scratch folder. Your ~/.kube/config and its current context are never read or changed, so a
# cluster you run for other work cannot be touched by mistake. Before any command reaches a
# cluster, guard() checks that:
#   the scratch folder is not inside ~/.kube;
#   a kind cluster named factory-m10 exists;
#   the lab kubeconfig holds one context, kind-factory-m10, and it is the current one;
#   that context's server is the address kind itself reports for factory-m10.
# Anything else is refused. The cluster name is fixed here and is not read from the environment.
# The scratch folder is chmod 700, so it must be a folder of the lab's own: strictly under
# M10_SCRATCH_BASE (default ~/factory), never $HOME or /, and not reached through a link or "..".
# Every kubectl call names the file and the context explicitly (k below).

set -euo pipefail

LAB_CLUSTER=factory-m10
LAB_CONTEXT=kind-factory-m10
LAB_HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAB_SCRATCH_BASE="${M10_SCRATCH_BASE:-$HOME/factory}"
LAB_SCRATCH="${M10_SCRATCH:-$LAB_SCRATCH_BASE/m10-scratch}"
LAB_KUBECONFIG="$LAB_SCRATCH/kubeconfig"
LAB_WATCHER_KUBECONFIG="$LAB_SCRATCH/watcher.kubeconfig"
LAB_WATCHER_CONTEXT=factory-m10-watcher
# Anything that runs kubectl without our flags still lands in the lab file, never in yours.
export KUBECONFIG="$LAB_KUBECONFIG"
GUARDED=0

# shellcheck source=versions.env
. "$LAB_HERE/versions.env"

die() {
  echo "$(basename "$0"): $*" >&2
  exit 1
}

need() {
  for tool in "$@"; do
    command -v "$tool" >/dev/null 2>&1 || die "$tool is not installed (run labs/tools/probe.sh --cluster)"
  done
}

# under_base PATH BASE: PATH is strictly inside BASE, with no ".." in it and BASE not "/".
under_base() {
  local path="${1%/}" base="${2%/}"
  case "/$path/" in */../* | */./*) return 1 ;; esac
  [ -n "$base" ] && [ -n "$path" ] || return 1
  case "$path/" in "$base"/?*) return 0 ;; esac
  return 1
}

check_scratch() {
  local home user_kube real real_base
  home="$(cd "$HOME" && pwd -P)"
  user_kube="$home/.kube"
  # Before anything is created or changed: the folder must be named inside the lab's own base.
  [ "${LAB_SCRATCH%/}" != "$HOME" ] && [ "${LAB_SCRATCH%/}" != "" ] ||
    die "refusing: the scratch folder $LAB_SCRATCH is your home folder or /"
  under_base "$LAB_SCRATCH" "$LAB_SCRATCH_BASE" ||
    die "refusing: the scratch folder $LAB_SCRATCH is not inside $LAB_SCRATCH_BASE (it is made private with chmod 700)"
  mkdir -p "$LAB_SCRATCH"
  # Again with links resolved, so a link inside the base cannot lead out of it.
  real="$(cd "$LAB_SCRATCH" && pwd -P)"
  real_base="$(cd "$LAB_SCRATCH_BASE" && pwd -P)"
  { [ "$real" != "$home" ] && [ "$real" != "/" ] && under_base "$real" "$real_base"; } ||
    die "refusing: the scratch folder $LAB_SCRATCH resolves to $real, outside $real_base"
  case "$real/" in
    "$user_kube"/*) die "refusing: the scratch folder $LAB_SCRATCH is inside ~/.kube" ;;
  esac
  [ ! -L "$LAB_KUBECONFIG" ] || die "refusing: $LAB_KUBECONFIG is a link"
  chmod 700 "$LAB_SCRATCH"
}

lab_cluster_exists() {
  kind get clusters 2>/dev/null | grep -qx "$LAB_CLUSTER"
}

kind_server() {
  kind get kubeconfig --name "$LAB_CLUSTER" 2>/dev/null | awk '$1 == "server:" {print $2; exit}'
}

file_contexts() {
  kubectl config get-contexts -o name --kubeconfig "$LAB_KUBECONFIG" 2>/dev/null | paste -sd, -
}

file_current_context() {
  kubectl config current-context --kubeconfig "$LAB_KUBECONFIG" 2>/dev/null || true
}

file_server() {
  kubectl config view --kubeconfig "$LAB_KUBECONFIG" \
    -o jsonpath="{.clusters[?(@.name==\"$LAB_CONTEXT\")].cluster.server}" 2>/dev/null || true
}

# guard: refuse unless the lab kubeconfig names the lab cluster and nothing else.
guard() {
  check_scratch
  [ -f "$LAB_KUBECONFIG" ] || die "no kubeconfig at $LAB_KUBECONFIG; run cluster/create.sh first"
  local contexts current server expected
  contexts="$(file_contexts)"
  current="$(file_current_context)"
  [ "$contexts" = "$LAB_CONTEXT" ] ||
    die "refusing: $LAB_KUBECONFIG holds the context(s) '$contexts', expected only $LAB_CONTEXT"
  [ "$current" = "$LAB_CONTEXT" ] ||
    die "refusing: the current context in $LAB_KUBECONFIG is '$current', not $LAB_CONTEXT"
  lab_cluster_exists || die "refusing: there is no kind cluster named $LAB_CLUSTER"
  server="$(file_server)"
  expected="$(kind_server)"
  [ -n "$server" ] && [ "$server" = "$expected" ] ||
    die "refusing: $LAB_CONTEXT points at '$server', but kind reports '$expected' for $LAB_CLUSTER"
  GUARDED=1
}

# k: kubectl against the lab cluster only, with the file and the context named every time.
k() {
  [ "$GUARDED" = 1 ] || die "internal error: a cluster command before the guard"
  kubectl --kubeconfig "$LAB_KUBECONFIG" --context "$LAB_CONTEXT" "$@"
}

# kw: kubectl as the read-only rollout watcher, from its own kubeconfig file.
kw() {
  [ "$GUARDED" = 1 ] || die "internal error: a cluster command before the guard"
  kubectl --kubeconfig "$LAB_WATCHER_KUBECONFIG" --context "$LAB_WATCHER_CONTEXT" "$@"
}

lab_kind_create() {
  kind create cluster --name "$LAB_CLUSTER" --image "$KIND_NODE_IMAGE" \
    --config "$LAB_HERE/kind.yaml" --kubeconfig "$LAB_KUBECONFIG" --wait 180s
}

lab_kind_kubeconfig() {
  kind get kubeconfig --name "$LAB_CLUSTER"
}

lab_kind_delete() {
  kind delete cluster --name "$LAB_CLUSTER" --kubeconfig "$LAB_KUBECONFIG"
}

lab_kind_load() {
  kind load docker-image "$1" --name "$LAB_CLUSTER"
}

# fetch_verified URL SHA256 FILE: download once, and use the file only if its hash matches.
fetch_verified() {
  local url="$1" want="$2" out="$3" got
  if [ -f "$out" ] && [ "$(sha256_of "$out")" = "$want" ]; then
    return 0
  fi
  curl -fsSL --retry 3 -o "$out.part" "$url"
  got="$(sha256_of "$out.part")"
  if [ "$got" != "$want" ]; then
    rm -f "$out.part"
    die "refusing: $url has sha256 $got, the pinned list says $want"
  fi
  mv "$out.part" "$out"
}

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  else
    shasum -a 256 "$1" | awk '{print $1}'
  fi
}

# image_entry REF: a kustomize `images:` entry that replaces repo[:tag] with repo@digest.
image_entry() {
  local ref="$1" repo digest
  digest="${ref##*@}"
  repo="${ref%@*}"
  repo="${repo%:*}"
  printf '  - name: %s\n    newName: %s\n    digest: %s\n' "$repo" "$repo" "$digest"
}
