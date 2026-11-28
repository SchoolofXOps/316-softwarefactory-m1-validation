#!/usr/bin/env bash
# A deterministic stand-in for `claude`, used to test factory/run-agent.sh without a subscription.
# It is called exactly like the real agent: flags as arguments, the prompt on stdin. The mode is
# read from a line "STUB_MODE: <mode>" in the prompt, so each test only needs its own ticket file.
#
# Modes: ok (edit one file, add one file, succeed) | error (is_error true) | hang (never returns)
#        | nojson (prints text, no JSON) | token (succeed and report whether the token is set)
set -u

prompt=$(cat)
mode=$(printf '%s\n' "$prompt" | sed -n 's/^STUB_MODE: *//p' | head -n 1)
mode=${mode:-ok}
stream=no
for a in "$@"; do [ "$a" = "stream-json" ] && stream=yes; done

# Emit a result the way the real agent does: one JSON object, or a stream of events ending in one.
emit() { # $1 = is_error (true|false), $2 = result text
  local result
  result=$(printf '{"type":"result","subtype":"success","is_error":%s,"result":"%s","num_turns":3,"duration_ms":1234,"total_cost_usd":0.01,"permission_denials":[],"terminal_reason":"completed"}' "$1" "$2")
  if [ "$stream" = yes ]; then
    printf '%s\n' '{"type":"system","subtype":"init","session_id":"stub"}'
    printf '%s\n' '{"type":"assistant","message":{"content":[{"type":"text","text":"working"}]}}'
  fi
  printf '%s\n' "$result"
}

case "$mode" in
  ok)
    echo "stub edit" >> README.md
    echo "stub new file" > stub-new-file.txt
    emit false "done; args: $*"
    ;;
  error)
    emit true "Failed to authenticate (stub)"
    ;;
  hang)
    # sleep in a loop so the process survives a polite signal, like a stuck agent would
    while true; do sleep 1; done
    ;;
  nojson)
    echo "this is not json"
    ;;
  token)
    if [ -n "${CLAUDE_CODE_OAUTH_TOKEN:-}" ]; then emit false "token_present=yes"; else emit false "token_present=no"; fi
    ;;
  *)
    echo "unknown stub mode: $mode" >&2
    exit 3
    ;;
esac
