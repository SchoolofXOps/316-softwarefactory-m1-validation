#!/usr/bin/env bash
# run-all.sh: judge every diff in diffs/ and collect the verdicts.
#
# usage: judge/run-all.sh <diff|grounded> <out-folder> [results-folder]
#   diff       the judge sees the one-line description and the diff
#   grounded   the judge also sees the results of the checks and the holdout categories, read from
#              <results-folder>/dNN/checks.txt and <results-folder>/dNN/holdout.json
# Run it from the root of your repository (factory/run-agent.sh needs it). One agent call per diff.
# Writes <out-folder>/dNN/{prompt.txt,result.json,summary.json,verdict.json} and verdicts.json.
set -u
COND=$1; OUT=$2; RESULTS=${3:-}
HERE=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$OUT"
for patch in "$HERE"/diffs/d*.patch; do
  id=$(basename "$patch" .patch)
  title=$(jq -r --arg id "$id" '.[$id]' "$HERE/diffs/titles.json")
  args=(--diff "$patch" --title "$title" --out "$OUT/$id")
  if [ "$COND" = grounded ]; then args+=(--checks "$RESULTS/$id/checks.txt" --holdout "$RESULTS/$id/holdout.json"); fi
  uv run python factory/judge.py run "${args[@]}" > /dev/null
  echo "$id: $(jq -r .verdict "$OUT/$id/verdict.json")"
done
jq -n 'reduce (inputs | {(input_filename | split("/")[-2]): .verdict}) as $v ({}; . + $v)' "$OUT"/d*/verdict.json > "$OUT/verdicts.json"
echo "verdicts: $OUT/verdicts.json"
