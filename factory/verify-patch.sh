#!/usr/bin/env bash
# verify-patch.sh: apply an agent's change.patch on a throwaway branch and judge it with commands,
# not with the agent's own report. Leaves your branch and working tree as they were.
#
# usage: factory/verify-patch.sh <change.patch> <output-folder>
# Writes into the folder: files-changed.txt, tests-after-patch.txt, known-bug-after-patch.txt,
#                         reproduce-after-patch.txt, rules-after-patch.txt
# Run it from the root of your repository, with a clean working tree.
set -u
PATCH=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
OUT=$2
mkdir -p "$OUT" && OUT=$(cd "$OUT" && pwd)
[ -f "$PATCH" ] || { echo "verify-patch: no such patch: $PATCH" >&2; exit 2; }
[ -z "$(git status --porcelain --untracked-files=no)" ] || { echo "verify-patch: working tree is not clean" >&2; exit 2; }

START=$(git rev-parse --abbrev-ref HEAD)
BRANCH=verify-$(date +%s)
git switch -q -c "$BRANCH" || exit 2
# Undo only what this script did. The patch was applied with --index, so a hard reset
# removes the files it added. Never run `git clean` here: it would delete the learner's
# own untracked files (worksheets, tickets), which are not ours to remove.
cleanup() { git reset -q --hard; git switch -q "$START"; git branch -q -D "$BRANCH"; }
trap cleanup EXIT

if ! git apply --index "$PATCH"; then echo "verify-patch: the patch does not apply" >&2; exit 1; fi

# which files did the change touch, and did it edit a test that existed before?
git diff --cached --name-status > "$OUT/files-changed.txt"
echo "--- modified or deleted tests that existed before (should be empty):" >> "$OUT/files-changed.txt"
git diff --cached --name-status | awk '$1 != "A" && $2 ~ /^tests\//' >> "$OUT/files-changed.txt"

uv run pytest -q > "$OUT/tests-after-patch.txt" 2>&1; echo "exit=$?" >> "$OUT/tests-after-patch.txt"
uv run pytest tests/known_bugs -q > "$OUT/known-bug-after-patch.txt" 2>&1; echo "exit=$?" >> "$OUT/known-bug-after-patch.txt"
: > "$OUT/reproduce-after-patch.txt"
for i in 1 2 3; do
  {
    echo "# run $i"
    uv run python scripts/reproduce_last_seat.py 2>&1
    echo "exit=$?"
  } >> "$OUT/reproduce-after-patch.txt"
done
if [ -f factory/check_last_seat_rules.py ]; then
  uv run python factory/check_last_seat_rules.py > "$OUT/rules-after-patch.txt" 2>&1; echo "exit=$?" >> "$OUT/rules-after-patch.txt"
fi
echo "verify-patch: results in $OUT"
