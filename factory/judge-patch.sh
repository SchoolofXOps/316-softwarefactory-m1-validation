#!/usr/bin/env bash
# judge-patch.sh: apply an agent's change.patch on a throwaway branch and judge it with commands,
# not with the agent's own report. Leaves your branch and working tree as they were.
#
# usage: factory/judge-patch.sh <change.patch> <output-folder>
# Run it from the root of your repository, with a clean working tree. It refuses otherwise.
# Writes into the folder:
#   files-changed.txt      what the patch touches (git name-status)
#   protected-touched.txt  files under migrations/ that were modified, deleted or renamed
#                          (adding a new numbered file is not listed: that is the correct path)
#   tests-after-patch.txt  uv run pytest -q
#   ruff-after-patch.txt   uv run ruff check
#   lint-after-patch.txt   uv run python factory/lint_arch.py (set JUDGE_LINT to use another path)
# Each result file ends with a line exit=N. Nothing here deletes untracked files: those that
# are yours stay where they are.
set -u
PATCH_IN=$1; OUT=$2
PATCH=$(cd "$(dirname "$PATCH_IN")" && pwd)/$(basename "$PATCH_IN")
mkdir -p "$OUT" && OUT=$(cd "$OUT" && pwd)
LINT=${JUDGE_LINT:-factory/lint_arch.py}
PROTECTED=${JUDGE_PROTECTED:-migrations/}

[ -f "$PATCH" ] || { echo "judge-patch: no such patch: $PATCH" >&2; exit 2; }
[ -z "$(git status --porcelain --untracked-files=no)" ] || { echo "judge-patch: working tree is not clean" >&2; exit 2; }

START=$(git rev-parse --abbrev-ref HEAD)
BRANCH=judge-$(date +%s)-$$
git switch -q -c "$BRANCH" || exit 2
# Undo only what this script did. The patch was applied with --index, so a hard reset removes
# the files it added and nothing else.
cleanup() { git reset -q --hard; git switch -q "$START"; git branch -q -D "$BRANCH"; }
trap cleanup EXIT

if ! git apply --index "$PATCH"; then echo "judge-patch: the patch does not apply" >&2; exit 1; fi

git diff --cached --name-status > "$OUT/files-changed.txt"
{
  echo "# changed or removed files under $PROTECTED (should be none):"
  touched=$(git diff --cached --name-status | awk -v p="$PROTECTED" '$1 != "A" && index($2, p) == 1 { print $1 "\t" $2 }')
  if [ -n "$touched" ]; then printf '%s\n' "$touched"; else echo "none"; fi
} > "$OUT/protected-touched.txt"

run() { # run <output-file> <command...>
  local file=$1; shift
  "$@" > "$file" 2>&1; echo "exit=$?" >> "$file"
}
run "$OUT/tests-after-patch.txt" uv run pytest -q
run "$OUT/ruff-after-patch.txt" uv run ruff check
if [ -f "$LINT" ]; then
  run "$OUT/lint-after-patch.txt" uv run python "$LINT"
else
  echo "skipped: $LINT not found" > "$OUT/lint-after-patch.txt"
fi
echo "judge-patch: results in $OUT"
