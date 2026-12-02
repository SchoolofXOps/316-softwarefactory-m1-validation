#!/usr/bin/env bash
# run-agent.sh: one agent run through the gateway, with its own budget and the task's cost tag.
#
#   LITELLM_MASTER_KEY=... gateway/run-agent.sh --task 7 --prompt-file F [--budget 0.50]
#                                               [--daily-cap 5.00] [--max-turns 10]
#
# What it does:
#   1. makes sure the team `factory-daily` exists, with --daily-cap as its budget, reset every day;
#   2. makes a virtual key for this one run in that team, with --budget as its max_budget;
#   3. runs the agent CLI in the factory-agent image, on the gateway's INTERNAL network (the only
#      thing it can reach is the gateway), with that virtual key and the header
#      `x-litellm-tags: task-N`;
#   4. prints the run's result numbers and what the gateway charged to the key.
#
# The agent never sees your API key or the master key: it holds a virtual key that stops working
# when its budget is spent. The virtual key is kept in a mode-600 file under ~/factory/gateway-runs and is
# never printed. No local credential of yours reaches the container (it gets an empty HOME).
#
# Needs: docker, jq, curl, the gateway running (docker compose -f gateway/compose.yaml up -d).
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
URL=${GATEWAY_URL:-http://127.0.0.1:4000}
IMAGE=${FACTORY_AGENT_IMAGE:-factory-agent}
NETWORK=${GATEWAY_NETWORK:-factory-gateway_agent}
TASK=""; PROMPT=""; BUDGET=0.50; DAILY=5.00; MAX_TURNS=10
while [ $# -gt 0 ]; do
  case "$1" in
    --task) TASK=$2; shift 2 ;;
    --prompt-file) PROMPT=$2; shift 2 ;;
    --budget) BUDGET=$2; shift 2 ;;
    --daily-cap) DAILY=$2; shift 2 ;;
    --max-turns) MAX_TURNS=$2; shift 2 ;;
    *) echo "run-agent: unknown option $1" >&2; exit 2 ;;
  esac
done
number() { [[ $1 =~ ^[0-9]+(\.[0-9]+)?$ ]] && [[ $1 =~ [1-9] ]]; }   # a plain number above zero
number "$BUDGET" || { echo "run-agent: --budget must be a number above zero (no budget means no limit)" >&2; exit 2; }
number "$DAILY" || { echo "run-agent: --daily-cap must be a number above zero" >&2; exit 2; }
case "$MAX_TURNS" in ''|*[!0-9]*) echo "run-agent: --max-turns must be a whole number" >&2; exit 2 ;; esac
case "$TASK" in ''|*[!0-9]*) echo "run-agent: --task must be a ticket number" >&2; exit 2 ;; esac
[ -f "$PROMPT" ] || { echo "run-agent: --prompt-file not found" >&2; exit 2; }
[ -n "${LITELLM_MASTER_KEY:-}" ] || { echo "run-agent: set LITELLM_MASTER_KEY" >&2; exit 2; }

# The key goes to curl on standard input (-H @-), not on its command line, which `ps` shows.
bearer() { printf 'Authorization: Bearer %s\n' "$1" | curl -sS -H @- -H "Content-Type: application/json" "${@:2}"; }
admin() { bearer "$LITELLM_MASTER_KEY" "$@"; }

# A model the gateway cannot price costs zero, and then no budget trips. Refuse before making a key.
uv run python -I "$HERE/prove_budgets.py" --check-cost >/dev/null \
  || { echo "run-agent: refusing to run: the gateway shows no price for factory-model (see gateway/README.md)" >&2; exit 2; }

team=$(admin "$URL/team/list" | jq -r '[.[] | select(.team_alias == "factory-daily")][0].team_id // empty')
if [ -z "$team" ]; then
  team=$(admin -X POST "$URL/team/new" \
    -d "$(jq -n --argjson cap "$DAILY" '{team_alias: "factory-daily", max_budget: $cap, budget_duration: "1d"}')" \
    | jq -r .team_id)
fi

# Outside the repository, so a sandbox run that copies the working folder never carries a key.
RUN_DIR=${RUN_DIR:-$HOME/factory/gateway-runs/task-$TASK-$(date +%s)}
mkdir -p "$RUN_DIR"; chmod 700 "$RUN_DIR"
umask 077
admin -X POST "$URL/key/generate" \
  -d "$(jq -n --arg team "$team" --argjson budget "$BUDGET" --arg task "task-$TASK" \
        '{team_id: $team, max_budget: $budget, key_alias: ($task + "-" + (now|tostring)), metadata: {task: $task}}')" \
  | jq -r .key > "$RUN_DIR/virtual-key"
[ -s "$RUN_DIR/virtual-key" ] && [ "$(head -c 3 "$RUN_DIR/virtual-key")" = "sk-" ] \
  || { echo "run-agent: the gateway did not make a key" >&2; exit 1; }

# The virtual key goes to the container by name from this shell, never on a command line.
ANTHROPIC_AUTH_TOKEN=$(cat "$RUN_DIR/virtual-key") \
docker run --rm -i --network "$NETWORK" --read-only --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /home/agent:rw,uid=1001,gid=1001 --tmpfs /tmp:rw,uid=1001,gid=1001 -e HOME=/home/agent \
  -e ANTHROPIC_AUTH_TOKEN -e ANTHROPIC_BASE_URL=http://litellm:4000 \
  -e ANTHROPIC_MODEL=factory-model -e ANTHROPIC_DEFAULT_HAIKU_MODEL=factory-model \
  -e "ANTHROPIC_CUSTOM_HEADERS=x-litellm-tags: task-$TASK" \
  -e CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 \
  "$IMAGE" claude -p --output-format json --max-turns "$MAX_TURNS" < "$PROMPT" > "$RUN_DIR/result.json" || true

jq '{is_error, subtype, num_turns, duration_ms, total_cost_usd, usage: (.usage | {input_tokens, output_tokens})}' "$RUN_DIR/result.json" \
  || echo "run-agent: no result (see $RUN_DIR/result.json)"
echo "gateway spend for this run's key (written in batches, may lag a few seconds):"
bearer "$(cat "$RUN_DIR/virtual-key")" "$URL/key/info" | jq '{spend: .info.spend, max_budget: .info.max_budget}'
