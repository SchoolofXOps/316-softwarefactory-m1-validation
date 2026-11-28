#!/usr/bin/env bash
# rehearse-gate.sh: run the steps of the workflow's gate on your own machine, on a patch.
#
# usage: factory/rehearse-gate.sh <change.patch> <scenarios-folder> <out-folder>
# Run it from the root of your repository. It never touches your working tree: the patch is applied
# to a throw-away clone of HEAD, the way the evaluate job applies it to a fresh checkout of the base.
#
#   1. apply the patch, record the patch sha256 and the tree id          (factory/bind.py apply)
#   2. install the clone's dependencies and run the default checks     (ruff, architecture lint, tests)
#   3. run the holdout scenarios against the clone                      (the evaluator's runner.py)
#   4. decide: pass only if the scenarios passed on the tree of step 1  (factory/bind.py decide)
#
# Writes into <out-folder>: binding.json, checks.txt, holdout.json (public: categories and counts),
# private-result.json (scenario names and messages: keep it to yourself).
# Exit 0 when the checks and the gate both pass, 1 when either fails, 2 on a usage error.
#
# Settings you can override (the tests use them): REHEARSE_SYNC, REHEARSE_CHECKS,
# REHEARSE_RUNNER (path to runner.py), REHEARSE_RUNNER_ARGS.
set -u
[ $# -eq 3 ] || { sed -n '2,13p' "$0" >&2; exit 2; }
PATCH=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
SCEN=$(cd "$2" && pwd) || exit 2
mkdir -p "$3" && OUT=$(cd "$3" && pwd)
ROOT=$(git rev-parse --show-toplevel) || exit 2
RUNNER=${REHEARSE_RUNNER:-$SCEN/../runner.py}
SYNC=${REHEARSE_SYNC:-uv sync --frozen}
# A list of commands separated by semicolons. Every one runs, so one failure does not hide another.
CHECKS=${REHEARSE_CHECKS:-uv run ruff check;uv run python factory/lint_arch.py;uv run pytest -q}
RUNNER_ARGS=${REHEARSE_RUNNER_ARGS:-}
[ -f "$PATCH" ] || { echo "no such patch: $PATCH" >&2; exit 2; }
[ -f "$RUNNER" ] || { echo "no runner: $RUNNER" >&2; exit 2; }

WORK=$(mktemp -d "${TMPDIR:-/tmp}/rehearse.XXXXXX")
trap 'rm -rf "$WORK"' EXIT
git clone -q "$ROOT" "$WORK/candidate" || exit 2

( cd "$WORK/candidate" && uv run python "$ROOT/factory/bind.py" apply --patch "$PATCH" --out "$OUT/binding.json" >/dev/null 2> "$OUT/bind.txt" ) \
  || { cat "$OUT/bind.txt" >&2; echo "the patch does not apply to HEAD" >&2; exit 2; }
echo "patch sha256: $(jq -r .patch_sha256 "$OUT/binding.json")"
echo "tree:         $(jq -r .tree "$OUT/binding.json")"

( cd "$WORK/candidate" && bash -c "$SYNC" ) > "$OUT/sync.txt" 2>&1
checks_rc=0
: > "$OUT/checks.txt"
IFS=';' read -r -a CHECK_LIST <<< "$CHECKS"
for check in "${CHECK_LIST[@]}"; do
  echo "\$ $check" >> "$OUT/checks.txt"
  ( cd "$WORK/candidate" && bash -c "$check" ) >> "$OUT/checks.txt" 2>&1
  rc=$?
  echo "exit=$rc" >> "$OUT/checks.txt"
  [ "$rc" -eq 0 ] || checks_rc=1
done
if [ "$checks_rc" -eq 0 ]; then echo "default checks: PASS"; else echo "default checks: FAIL (see $OUT/checks.txt)"; fi

# shellcheck disable=SC2086
eval "python3 \"$RUNNER\" --candidate \"$WORK/candidate\" --scenarios \"$SCEN\" --out-dir \"$OUT\" $RUNNER_ARGS" > "$OUT/runner.txt" 2>&1
if [ -f "$OUT/holdout.json" ]; then sed -n '/^  [a-z_]*:/p' "$OUT/runner.txt"; else cat "$OUT/runner.txt"; fi

verdict=$(uv run python "$ROOT/factory/bind.py" decide --binding "$OUT/binding.json" --holdout "$OUT/holdout.json" 2> "$OUT/decide.txt" | head -1)
echo "gate: ${verdict#verdict=}"
case "$verdict" in verdict=pass*) gate_ok=1 ;; *) gate_ok=0 ;; esac
[ "$checks_rc" -eq 0 ] && [ "$gate_ok" -eq 1 ]
