#!/usr/bin/env bash
# connect.sh: point Argo CD at the GitOps folder of your repository and let it sync.
#
#   cluster/connect.sh https://github.com/OWNER/REPO.git [BRANCH]
#
# Argo CD reads a public repository without a credential. A URL of a git server inside the
# cluster (http://NAME.NAMESPACE.svc.cluster.local/...) is accepted too.

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$HERE/lib.sh"

url="${1:-}"
branch="${2:-main}"
github='^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\.git$'
incluster='^http://[a-z0-9-]+\.[a-z0-9-]+\.svc\.cluster\.local(:[0-9]+)?/[A-Za-z0-9_./-]+$'
[[ "$url" =~ $github || "$url" =~ $incluster ]] ||
  die "usage: connect.sh https://github.com/OWNER/REPO.git [BRANCH]"
[[ "$branch" =~ ^[A-Za-z0-9_./-]+$ ]] || die "the branch name has characters it should not"

need kind kubectl
guard
for file in project.yaml application.yaml; do
  sed -e "s#https://github.com/OWNER/REPO.git#$url#" -e "s#targetRevision: main#targetRevision: $branch#" \
    "$HERE/../deploy/argocd/$file" | k apply -f -
done
echo "connect: Argo CD now follows deploy/courseflow on $branch of $url"
