#!/usr/bin/env bash
# run-agent.sh: run a coding agent headless, on a COPY of this repository, inside a disposable
# container, with limits enforced from outside the agent. Every later module calls this wrapper.
#
# usage: factory/run-agent.sh <ticket-file> [--max-turns N] [--timeout SECONDS] [--budget USD]
#                             [--tools "<allowed tools>"] [--out DIR] [--stream]
#
# exit codes: 0 completed, 1 the agent reported is_error or returned no result,
#             124 wall-clock timeout, 2 refused to start.
#
# Environment:
#   FACTORY_AGENT_ENV    token file, one line CLAUDE_CODE_OAUTH_TOKEN=... (default ~/factory/.agent.env)
#   FACTORY_AGENT_CMD    the agent command inside the container (default: claude). If the value is a
#                        file on this machine it is copied into the container and run from there.
#   FACTORY_AGENT_IMAGE  the agent image (default: factory-agent)
set -u

MAX_TURNS=25
TIMEOUT=600
BUDGET=""
TOOLS="Read,Edit,Write,Glob,Grep,Bash(uv run pytest:*)"
OUT=""
STREAM=no
IMAGE=${FACTORY_AGENT_IMAGE:-factory-agent}
AGENT_CMD=${FACTORY_AGENT_CMD:-claude}
TOKEN_FILE=${FACTORY_AGENT_ENV:-$HOME/factory/.agent.env}

refuse() { echo "run-agent: $*" >&2; exit 2; }
usage() {
  echo "usage: factory/run-agent.sh <ticket-file> [--max-turns N] [--timeout SECONDS] [--budget USD]" >&2
  echo "                            [--tools \"<allowed tools>\"] [--out DIR] [--stream]" >&2
}

# --- arguments --------------------------------------------------------------------------------
[ $# -ge 1 ] || { usage; exit 2; }
TICKET=$1; shift
while [ $# -gt 0 ]; do
  case "$1" in
    --max-turns|--timeout|--budget|--tools|--out)
      [ $# -ge 2 ] || { usage; refuse "$1 needs a value"; }
      case "$1" in
        --max-turns) MAX_TURNS=$2 ;;
        --timeout)   TIMEOUT=$2 ;;
        --budget)    BUDGET=$2 ;;
        --tools)     TOOLS=$2 ;;
        --out)       OUT=$2 ;;
      esac
      shift 2 ;;
    --stream) STREAM=yes; shift ;;
    *) usage; refuse "unknown option: $1" ;;
  esac
done
case "$MAX_TURNS" in ''|*[!0-9]*) refuse "--max-turns must be a whole number" ;; esac
case "$TIMEOUT" in ''|*[!0-9]*) refuse "--timeout must be a whole number of seconds" ;; esac

# --- refuse to start --------------------------------------------------------------------------
# A stray API key silently wins over the subscription token in print mode and would bill the
# wrong account, so it is a hard stop, not a warning.
[ -z "${ANTHROPIC_API_KEY:-}" ] || refuse "ANTHROPIC_API_KEY is set in this shell. Unset it: this course signs in with your subscription token."
[ -f "$TICKET" ] || refuse "ticket file not found: $TICKET"
docker info >/dev/null 2>&1 || refuse "Docker is not running (or this user cannot reach it)."
# Only the path is checked here. The file is never read, printed or sourced by this script.
[ -f "$TOKEN_FILE" ] || refuse "token file not found: $TOKEN_FILE (set FACTORY_AGENT_ENV; it holds one line CLAUDE_CODE_OAUTH_TOKEN=...)"
docker image inspect "$IMAGE" >/dev/null 2>&1 || refuse "agent image '$IMAGE' not found. Build it: docker build -f factory/agent.Dockerfile -t $IMAGE ."
REPO=$(git rev-parse --show-toplevel 2>/dev/null) || refuse "run this from inside your git repository"
git -C "$REPO" rev-parse --verify HEAD >/dev/null 2>&1 || refuse "the repository has no commit yet"
if [ "$AGENT_CMD" != "${AGENT_CMD#*/}" ] && [ ! -f "$AGENT_CMD" ]; then refuse "FACTORY_AGENT_CMD is not a file: $AGENT_CMD"; fi

# --- output folder ----------------------------------------------------------------------------
[ -n "$OUT" ] || OUT="$REPO/factory/runs/$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$OUT" || refuse "cannot create $OUT"
OUT=$(cd "$OUT" && pwd -P)

if [ -n "$(git -C "$REPO" status --porcelain --untracked-files=no)" ]; then
  echo "run-agent: note: uncommitted changes are NOT in the copy; the agent sees HEAD only." >&2
fi

# --- container, always removed ----------------------------------------------------------------
NAME="factory-agent-$$-$(date +%s)"
# shellcheck disable=SC2329  # called by the traps below
cleanup() { docker rm -f "$NAME" >/dev/null 2>&1; }
# shellcheck disable=SC2329
on_signal() { echo "run-agent: interrupted, removing container" >&2; cleanup; exit 130; }
trap cleanup EXIT
trap on_signal INT TERM

# The token reaches the container only through --env-file. This script does not read the file.
docker run -d --init --name "$NAME" --env-file "$TOKEN_FILE" "$IMAGE" sleep infinity >/dev/null \
  || refuse "could not start the container"

# The agent works on a copy of the committed state. No bind mount: see the lab for why.
git -C "$REPO" archive HEAD | docker exec -i "$NAME" tar -x -C /work || refuse "could not copy the repository into the container"
docker exec -w /work "$NAME" sh -c 'git init -q && git add -A && git commit -q -m baseline' || refuse "could not make the baseline commit"
BASE=$(docker exec -w /work "$NAME" git rev-parse HEAD)

AGENT_PATH=$AGENT_CMD
if [ -f "$AGENT_CMD" ]; then
  docker cp "$AGENT_CMD" "$NAME:/opt/agent-cmd" || refuse "could not copy the agent command"
  AGENT_PATH=/opt/agent-cmd
fi

# The prompt is the ticket plus one fixed instruction line. It goes in on stdin, so it never
# appears in a process list and needs no quoting.
PROMPT=$(mktemp "${TMPDIR:-/tmp}/run-agent-prompt.XXXXXX") || refuse "cannot create a temp file"
{ echo "Implement the ticket below in this repository, run the tests, then stop and report what you did."; echo; cat "$TICKET"; } > "$PROMPT"
trap 'rm -f "$PROMPT"; cleanup' EXIT

FMT=json; RESULT_FILE=$OUT/result.json
if [ "$STREAM" = yes ]; then FMT=stream-json; RESULT_FILE=$OUT/events.jsonl; fi
ARGS=(-p --output-format "$FMT")
[ "$STREAM" = yes ] && ARGS+=(--verbose)   # stream-json needs --verbose in print mode
ARGS+=(--max-turns "$MAX_TURNS" --permission-mode acceptEdits --allowedTools "$TOOLS")
[ -z "$BUDGET" ] || ARGS+=(--max-budget-usd "$BUDGET")

# --- run, with a wall-clock limit enforced from outside ---------------------------------------
START=$SECONDS
timed_out=0
docker exec -i -w /work "$NAME" "$AGENT_PATH" "${ARGS[@]}" < "$PROMPT" > "$RESULT_FILE" 2> "$OUT/agent.stderr" &
EXEC_PID=$!
while kill -0 "$EXEC_PID" 2>/dev/null; do
  if [ $((SECONDS - START)) -ge "$TIMEOUT" ]; then
    timed_out=1
    docker kill "$NAME" >/dev/null 2>&1   # stops the agent however stuck it is
    break
  fi
  sleep 1
done
wait "$EXEC_PID" 2>/dev/null
WALL=$((SECONDS - START))
# A killed container keeps its file system, so start it again to read the work out.
[ "$timed_out" -eq 0 ] || docker start "$NAME" >/dev/null

# --- the change, as a patch against the baseline (new files included) -----------------------
docker exec -w /work "$NAME" sh -c "git add -A && git diff --cached --binary --no-color $BASE" > "$OUT/change.patch"
FILES=$(docker exec -w /work "$NAME" sh -c "git diff --cached --name-only $BASE | wc -l" | tr -d ' \r')

# --- summary.json, built by node inside the container (the host needs no JSON tool) ------------
# shellcheck disable=SC2016  # the JavaScript must reach node untouched by the shell
SUMMARY_JS='
const fs = require("fs");
const [ticket, timedOut, wall, files, maxTurns, timeout, budget, tools] = process.argv.slice(1);
const raw = fs.readFileSync(0, "utf8");
let r = null;
try { r = JSON.parse(raw); } catch (e) {
  // stream-json: one event per line, the last "result" event is the outcome
  for (const line of raw.split("\n")) { try { const o = JSON.parse(line); if (o && o.type === "result") r = o; } catch (e2) {} }
}
if (r && r.type !== "result") r = null;   // valid JSON that is not a result (for example a bare number)
const isErr = r ? r.is_error === true : null;
let reason;
if (timedOut === "1") reason = "timeout";
else if (!r) reason = "no_result";
else if (isErr) reason = "is_error";
else reason = "completed";
const pick = (k) => (r && r[k] !== undefined ? r[k] : null);
const summary = {
  ticket, exit_reason: reason, is_error: isErr, num_turns: pick("num_turns"), duration_ms: pick("duration_ms"),
  total_cost_usd: pick("total_cost_usd"), permission_denials: r && r.permission_denials ? r.permission_denials : [],
  files_changed: Number(files), wall_seconds: Number(wall),
  limits: { max_turns: Number(maxTurns), timeout: Number(timeout), budget: budget === "" ? null : Number(budget), tools },
};
const code = { timeout: 124, no_result: 1, is_error: 1, completed: 0 }[reason];
const line = `${reason}: ${summary.num_turns ?? "?"} turns, ${summary.wall_seconds} s, cost ${summary.total_cost_usd ?? "?"} USD (estimate), ${summary.files_changed} files changed, ${summary.permission_denials.length} permission denials`;
console.log(line);
console.log(JSON.stringify(summary, null, 2));
process.exitCode = code;
'
rc=0
SUMMARY_OUT=$(docker exec -i "$NAME" node -e "$SUMMARY_JS" "$TICKET" "$timed_out" "$WALL" "$FILES" "$MAX_TURNS" "$TIMEOUT" "$BUDGET" "$TOOLS" < "$RESULT_FILE") || rc=$?
printf '%s\n' "${SUMMARY_OUT#*$'\n'}" > "$OUT/summary.json"
# Show the output folder relative to the repository when it is inside it.
SHOWN=${OUT#"$REPO"/}
echo "run-agent: ${SUMMARY_OUT%%$'\n'*}  (output: $SHOWN)"
exit "$rc"
