#!/usr/bin/env bash
# Tests for factory/run-agent.sh. Plain bash, no test framework, no subscription needed:
# the agent is replaced by tests/stub-agent.sh through FACTORY_AGENT_CMD.
# Needs Docker running and the agent image built (see the README).
# Prints PASS/FAIL per case and exits non-zero if any case failed.
set -u

here=$(cd "$(dirname "$0")" && pwd)
wrapper=$here/../run-agent.sh
stub=$here/stub-agent.sh
work=$(mktemp -d "${TMPDIR:-/tmp}/run-agent-test.XXXXXX")
trap 'rm -rf "$work"' EXIT

passed=0; failed=0
pass() { echo "PASS: $1"; passed=$((passed + 1)); }
fail() { echo "FAIL: $1${2:+ ($2)}"; failed=$((failed + 1)); }
expect_eq() { # name expected actual
  if [ "$2" = "$3" ]; then pass "$1"; else fail "$1" "expected '$2', got '$3'"; fi
}
expect_true() { # name command...   (the command's exit status is the assertion)
  local name=$1; shift
  if "$@" >/dev/null 2>&1; then pass "$name"; else fail "$name" "command failed: $*"; fi
}
# Read one top-level or nested key from a pretty-printed JSON file (no jq on purpose).
jget() { # file key
  sed -n 's/^ *"'"$2"'": \(.*[^,]\),\{0,1\}$/\1/p' "$1" | head -n 1 | sed 's/^"\(.*\)"$/\1/'
}
agent_containers() { docker ps -a --filter name=factory-agent- -q | sort; }

# --- fixtures: a tiny git repository standing in for the learner's repository ---------------
repo=$work/repo
mkdir -p "$repo" && cd "$repo" || exit 1
git init -q . && git config user.email t@example.com && git config user.name t
echo "# fixture" > README.md
mkdir app && echo "print('hi')" > app/main.py
printf '.venv/\nfactory/runs/\n' > .gitignore
git add -A && git commit -q -m fixture

ticket() { printf 'STUB_MODE: %s\n\nDo the thing.\n' "$1" > "$work/ticket-$1.md"; echo "$work/ticket-$1.md"; }
token_file=$work/agent.env
secret="sentinel-$RANDOM$RANDOM-not-a-real-token"
echo "CLAUDE_CODE_OAUTH_TOKEN=$secret" > "$token_file"; chmod 600 "$token_file"

# Run the wrapper; stdout/stderr and exit code are kept for assertions.
run() { # extra env assignments are passed through "env"
  rc=0
  env FACTORY_AGENT_ENV="$token_file" FACTORY_AGENT_CMD="$stub" "$@" >"$work/stdout" 2>"$work/stderr" || rc=$?
}

before=$(agent_containers)

# --- 1. refusals: exit 2, clear message -----------------------------------------------------
t_ok=$(ticket ok)

run ANTHROPIC_API_KEY=sk-test "$wrapper" "$t_ok" --out "$work/o1"
expect_eq "refuse: ANTHROPIC_API_KEY set -> exit 2" 2 "$rc"
expect_true "refuse: API key message names the variable" grep -q ANTHROPIC_API_KEY "$work/stderr"
expect_true "refuse: nothing written to --out" test ! -e "$work/o1"

run "$wrapper" "$work/does-not-exist.md" --out "$work/o2"
expect_eq "refuse: missing ticket -> exit 2" 2 "$rc"
expect_true "refuse: missing ticket message" grep -qi 'ticket' "$work/stderr"

run DOCKER_HOST=unix:///nonexistent/docker.sock "$wrapper" "$t_ok" --out "$work/o3"
expect_eq "refuse: Docker not running -> exit 2" 2 "$rc"
expect_true "refuse: Docker message" grep -qi 'docker' "$work/stderr"

run FACTORY_AGENT_ENV="$work/no-such-token-file" "$wrapper" "$t_ok" --out "$work/o4"
expect_eq "refuse: token file missing -> exit 2" 2 "$rc"
expect_true "refuse: token message names the setting" grep -q FACTORY_AGENT_ENV "$work/stderr"

run "$wrapper"
expect_eq "refuse: no arguments -> exit 2 with usage" 2 "$rc"
run "$wrapper" "$t_ok" --bogus
expect_eq "refuse: unknown option -> exit 2" 2 "$rc"

# --- 2. success path: copy isolation, patch, summary ------------------------------------------
out=$work/ok
run "$wrapper" "$t_ok" --max-turns 7 --timeout 120 --budget 0.50 --tools "Read,Edit" --out "$out"
expect_eq "success: exit 0" 0 "$rc"
for f in result.json change.patch agent.stderr summary.json; do
  expect_true "success: $f written" test -e "$out/$f"
done
expect_eq "success: exit_reason" completed "$(jget "$out/summary.json" exit_reason)"
expect_eq "success: is_error false" false "$(jget "$out/summary.json" is_error)"
expect_eq "success: num_turns from the result" 3 "$(jget "$out/summary.json" num_turns)"
expect_eq "success: duration_ms from the result" 1234 "$(jget "$out/summary.json" duration_ms)"
expect_eq "success: total_cost_usd from the result" 0.01 "$(jget "$out/summary.json" total_cost_usd)"
expect_eq "success: files_changed counts edit and new file" 2 "$(jget "$out/summary.json" files_changed)"
expect_eq "success: limits.max_turns" 7 "$(jget "$out/summary.json" max_turns)"
expect_eq "success: limits.timeout" 120 "$(jget "$out/summary.json" timeout)"
expect_eq "success: limits.budget" 0.5 "$(jget "$out/summary.json" budget)"
expect_eq "success: limits.tools" "Read,Edit" "$(jget "$out/summary.json" tools)"
expect_true "success: wall_seconds present" grep -q '"wall_seconds"' "$out/summary.json"
expect_true "success: ticket path recorded" grep -q 'ticket-ok.md' "$out/summary.json"
expect_true "success: flags reach the agent" grep -q -- '--max-turns 7 --permission-mode acceptEdits --allowedTools Read,Edit --max-budget-usd 0.50' "$out/result.json"
expect_true "success: one human summary line on stdout" grep -q 'completed' "$work/stdout"
# Copy isolation: the host tree is untouched, the change lives only in the patch.
expect_eq "isolation: host work tree is clean after the run" "" "$(git -C "$repo" status --porcelain --untracked-files=all | grep -v '^?? factory/runs' | head)"
expect_eq "isolation: host README unchanged" "# fixture" "$(cat "$repo/README.md")"
expect_true "isolation: host has no stub-new-file.txt" test ! -e "$repo/stub-new-file.txt"
expect_true "patch: contains the edit" grep -q '^+stub edit' "$out/change.patch"
expect_true "patch: contains the new file" grep -q 'stub-new-file.txt' "$out/change.patch"
expect_true "patch: applies cleanly to a fresh checkout" bash -c "rm -rf '$work/fresh' && git clone -q '$repo' '$work/fresh' && git -C '$work/fresh' apply --check '$out/change.patch'"

# The human line shows the output folder relative to the repository when it is inside it.
run "$wrapper" "$t_ok" --out "$repo/factory/runs/rel"
expect_true "stdout: output path is relative to the repository" grep -q '(output: factory/runs/rel)' "$work/stdout"

# --- 3. other result modes ------------------------------------------------------------------
t_err=$(ticket error); out=$work/err
run "$wrapper" "$t_err" --out "$out"
expect_eq "is_error: exit 1" 1 "$rc"
expect_eq "is_error: exit_reason" is_error "$(jget "$out/summary.json" exit_reason)"
expect_eq "is_error: is_error true even though subtype says success" true "$(jget "$out/summary.json" is_error)"

t_nj=$(ticket nojson); out=$work/nojson
run "$wrapper" "$t_nj" --out "$out"
expect_eq "no_result: exit 1" 1 "$rc"
expect_eq "no_result: exit_reason" no_result "$(jget "$out/summary.json" exit_reason)"

# --- 4. timeout enforced from outside, container removed ---------------------------------------
t_hang=$(ticket hang); out=$work/hang
start=$(date +%s)
run "$wrapper" "$t_hang" --timeout 4 --out "$out"
elapsed=$(( $(date +%s) - start ))
expect_eq "timeout: exit 124" 124 "$rc"
expect_eq "timeout: exit_reason" timeout "$(jget "$out/summary.json" exit_reason)"
expect_true "timeout: returned promptly (under 60 s)" test "$elapsed" -lt 60
expect_true "timeout: patch file still written" test -e "$out/change.patch"
expect_eq "timeout: no container left behind" "$before" "$(agent_containers)"

# --- 5. interruption removes the container --------------------------------------------------
# (SIGTERM, because a non-interactive shell starts background jobs with SIGINT ignored; the
# script traps INT and TERM the same way.)
env FACTORY_AGENT_ENV="$token_file" FACTORY_AGENT_CMD="$stub" "$wrapper" "$t_hang" --timeout 120 --out "$work/intr" >/dev/null 2>&1 &
pid=$!
for _ in $(seq 1 60); do [ "$(agent_containers)" != "$before" ] && break; sleep 0.5; done
expect_true "interrupt: container is running before the signal" test "$(agent_containers)" != "$before"
kill -TERM "$pid"; wait "$pid" 2>/dev/null
expect_eq "interrupt: no container left behind" "$before" "$(agent_containers)"

# --- 6. the token never leaves the env file ----------------------------------------------------
t_tok=$(ticket token); out=$work/token
run "$wrapper" "$t_tok" --out "$out"
expect_eq "token: reached the agent (stub reports it)" "yes" "$(sed -n 's/.*token_present=\([a-z]*\).*/\1/p' "$out/result.json")"
leaks=$(grep -rl -- "$secret" "$out" "$work/stdout" "$work/stderr" "$work/o1" "$work/ok" "$work/err" "$work/hang" 2>/dev/null | head)
expect_eq "token: value absent from every output file and from stdout/stderr" "" "$leaks"

# --- 7. stream mode (used by the deep dive) --------------------------------------------------
out=$work/stream
run "$wrapper" "$t_ok" --stream --out "$out"
expect_eq "stream: exit 0" 0 "$rc"
expect_true "stream: events.jsonl written" test -s "$out/events.jsonl"
expect_eq "stream: summary found the result event" completed "$(jget "$out/summary.json" exit_reason)"

# --- 8. final: nothing left running ----------------------------------------------------------
expect_eq "cleanup: no factory-agent container left after the whole suite" "$before" "$(agent_containers)"

echo
echo "$passed passed, $failed failed"
[ "$failed" -eq 0 ]
