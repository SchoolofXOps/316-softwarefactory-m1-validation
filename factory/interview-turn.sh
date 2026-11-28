#!/usr/bin/env bash
# interview-turn.sh: run the spec interview one turn at a time with `claude -p`.
# Each call is a separate, non-interactive run; the session id ties the turns together.
#
# usage: factory/interview-turn.sh start <request-file>
#        factory/interview-turn.sh answer "<the author's answer>"
# Run from the root of your repository. State and a readable transcript go to .factory-interview/.
# (Interactively you do not need this script: claude "$(cat factory/prompts/spec-interview.md request.md)")
set -u
DIR=.factory-interview
TOOLS='Read,Glob,Grep,Write(specs/*.md)'   # the agent may read, and write one spec; nothing else
MAX_TURNS=12
mkdir -p "$DIR"
[ -z "${ANTHROPIC_API_KEY:-}" ] || { echo "interview-turn: unset ANTHROPIC_API_KEY (this course uses your subscription)" >&2; exit 2; }

# Pull one field out of the JSON the agent prints. Python is already needed by the course; jq is not.
field() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get(sys.argv[2]) or "")' "$DIR/last.json" "$1"; }

case "${1:-}" in
  start)
    [ -f "${2:-}" ] || { echo "usage: $0 start <request-file>" >&2; exit 2; }
    [ -f specs/TEMPLATE.md ] || { echo "interview-turn: specs/TEMPLATE.md not found" >&2; exit 2; }
    : > "$DIR/transcript.md"
    { cat factory/prompts/spec-interview.md; cat "$2"; } > "$DIR/prompt.md"
    printf '## Request\n\n%s\n' "$(cat "$2")" >> "$DIR/transcript.md"
    claude -p --output-format json --max-turns "$MAX_TURNS" --allowedTools "$TOOLS" < "$DIR/prompt.md" > "$DIR/last.json" 2> "$DIR/stderr.txt"
    ;;
  answer)
    [ -f "$DIR/session" ] || { echo "interview-turn: run start first" >&2; exit 2; }
    [ -n "${2:-}" ] || { echo "usage: $0 answer \"text\"" >&2; exit 2; }
    printf '\n## Author\n\n%s\n' "$2" >> "$DIR/transcript.md"
    # the answer goes in on stdin, so an answer that starts with "-" is not read as an option
    printf '%s' "$2" | claude -p --resume "$(cat "$DIR/session")" --output-format json --max-turns "$MAX_TURNS" --allowedTools "$TOOLS" > "$DIR/last.json" 2> "$DIR/stderr.txt"
    ;;
  *) echo "usage: $0 start <request-file> | answer \"text\"" >&2; exit 2 ;;
esac
rc=$?
field session_id > "$DIR/session"
if [ "$(field is_error)" = "True" ] || [ "$rc" -ne 0 ]; then echo "interview-turn: the run failed (exit $rc); see $DIR/last.json" >&2; exit 1; fi
printf '\n## Agent\n\n%s\n' "$(field result)" >> "$DIR/transcript.md"
field result
