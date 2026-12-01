#!/usr/bin/env bash
# sandbox.sh: run the agent, or the checks on its work, in a container that cannot reach the network
# except through one allowlisting proxy. Works on a laptop (Docker Desktop, macOS or Linux) and on a
# GitHub-hosted runner. It needs only the docker CLI and tar.
#
#   sandbox.sh up|down|status|proxy-log  [--name N]
#   sandbox.sh agent  --workdir DIR --prompt-file F --out DIR [--resume ID] [--max-turns N]
#                     [--timeout S] [--tools T] [--name N] [--env-file F | --token-env]
#   sandbox.sh nonet  --workdir DIR [--timeout S] [--name N] -- COMMAND [ARGS...]
#   sandbox.sh run-probe MODE ...        (see run-probes.sh)
#
# What the agent container is (every item is checked by sandbox/tests and by the probes):
#   an internal Docker network: no route to anywhere; a proxy on it is the only way out
#   non-root user 1001, all capabilities dropped, no-new-privileges, pids/memory/CPU limits,
#   read-only root file system, tmpfs for /tmp and /work, no Docker socket, no host mounts.
#   The repository copy goes in through a tar pipe, and the change comes out as a patch.
# `nonet` is the same container with NO network at all and NO credential: for the gates that
# execute the agent's code.
#
# The token reaches the agent container in one way only: by NAME from this process's environment
# (--token-env) or through `docker --env-file` (--env-file). This script never reads or prints it.
#
# Exit codes (agent): 0 completed, 1 agent error or no result, 124 timeout, 2 refused to start.
set -u

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=images.env
. "$HERE/images.env"
NAME=${SANDBOX_NAME:-factory-sandbox}
IMAGE=${FACTORY_AGENT_IMAGE:-factory-agent}
TOKEN_FILE=${FACTORY_AGENT_ENV:-$HOME/factory/.agent.env}

refuse() { echo "sandbox: $*" >&2; exit 2; }
net_int() { echo "$NAME-int"; }
net_ext() { echo "$NAME-ext"; }
proxy_name() { echo "$NAME-proxy"; }
state_vol() { echo "$NAME-agent-state"; }

hardening() {   # arguments shared by every agent-side container
  printf '%s\n' --user 1001:1001 --cap-drop ALL --security-opt no-new-privileges --read-only \
    --pids-limit "${SANDBOX_PIDS:-512}" --memory "${SANDBOX_MEMORY:-3g}" --cpus "${SANDBOX_CPUS:-2}" \
    --tmpfs /tmp:rw,size=512m,uid=1001,gid=1001 \
    --tmpfs /work:rw,exec,size=2g,uid=1001,gid=1001,mode=0755 \
    -e UV_NO_SYNC=1 -e UV_CACHE_DIR=/tmp/uv-cache -e RUFF_CACHE_DIR=/tmp/ruff-cache \
    -e PYTHONDONTWRITEBYTECODE=1 -e PYTEST_ADDOPTS="-p no:cacheprovider"
}

proxy_env() {   # the agent reaches the outside only through the proxy; loopback stays inside the container
  printf '%s\n' -e HTTPS_PROXY=http://proxy:3128 -e HTTP_PROXY=http://proxy:3128 \
    -e https_proxy=http://proxy:3128 -e http_proxy=http://proxy:3128 \
    -e NO_PROXY=localhost,127.0.0.1,::1 -e no_proxy=localhost,127.0.0.1,::1
}

cmd_up() {
  docker info >/dev/null 2>&1 || refuse "Docker is not running"
  docker network inspect "$(net_int)" >/dev/null 2>&1 || docker network create --internal "$(net_int)" >/dev/null || refuse "cannot create the internal network"
  docker network inspect "$(net_ext)" >/dev/null 2>&1 || docker network create "$(net_ext)" >/dev/null || refuse "cannot create the proxy's outer network"
  if [ "$(docker inspect -f '{{.State.Running}}' "$(proxy_name)" 2>/dev/null)" != true ]; then
    docker rm -f "$(proxy_name)" >/dev/null 2>&1
    docker run -d --name "$(proxy_name)" --network "$(net_ext)" --read-only \
      --cap-drop ALL --cap-add SETUID --cap-add SETGID --cap-add CHOWN --security-opt no-new-privileges \
      --pids-limit 100 --memory 256m \
      --tmpfs /var/run/squid:rw,mode=0755 --tmpfs /var/spool/squid:rw --tmpfs /var/log/squid:rw,mode=0777 --tmpfs /tmp \
      -v "$HERE/proxy/squid.conf:/etc/squid/squid.conf:ro" -v "$HERE/allowlist.txt:/etc/squid/allowlist.txt:ro" \
      --entrypoint squid "$PROXY_IMAGE" -f /etc/squid/squid.conf -NYC >/dev/null || refuse "cannot start the proxy"
    docker network connect --alias proxy "$(net_int)" "$(proxy_name)" || refuse "cannot attach the proxy to the internal network"
    for _ in $(seq 1 30); do
      docker exec -u proxy "$(proxy_name)" test -f /var/log/squid/access.log 2>/dev/null && break
      sleep 0.3
    done
  fi
  echo "sandbox: up ($(net_int), proxy $(proxy_name))"
}

cmd_down() {
  docker rm -f "$(proxy_name)" >/dev/null 2>&1
  docker network rm "$(net_int)" "$(net_ext)" >/dev/null 2>&1
  docker volume rm "$(state_vol)" >/dev/null 2>&1
  echo "sandbox: down"
}

cmd_status() {
  docker inspect -f 'proxy {{.Name}} running={{.State.Running}}' "$(proxy_name)" 2>&1
  docker network inspect -f 'network {{.Name}} internal={{.Internal}}' "$(net_int)" "$(net_ext)" 2>&1
}

cmd_proxy_log() { docker exec -u proxy "$(proxy_name)" cat /var/log/squid/access.log; }

# --- copy a directory into /work of a running container (no .git, no output folder) ------------
copy_in() {  # container workdir
  COPYFILE_DISABLE=1 tar -C "$2" --exclude=./.git --exclude=./.venv --exclude=./factory/runs --exclude='./.factory-run/agent-*' -cf - . \
    | docker exec -i "$1" tar -x --warning=no-unknown-keyword -C /work
}

parse_common() {  # sets WORKDIR PROMPT OUT RESUME MAX_TURNS TIMEOUT TOOLS ENVMODE; rest in REST
  WORKDIR=""; PROMPT=""; OUT=""; RESUME=""; MAX_TURNS=25; TIMEOUT=600
  TOOLS="Read,Edit,Write,Glob,Grep,Bash(uv run pytest:*)"; ENVMODE=""; REST=()
  while [ $# -gt 0 ]; do
    case "$1" in
      --workdir) WORKDIR=$2; shift 2 ;;
      --prompt-file) PROMPT=$2; shift 2 ;;
      --out) OUT=$2; shift 2 ;;
      --resume) RESUME=$2; shift 2 ;;
      --max-turns) MAX_TURNS=$2; shift 2 ;;
      --timeout) TIMEOUT=$2; shift 2 ;;
      --tools) TOOLS=$2; shift 2 ;;
      --name) NAME=$2; shift 2 ;;
      --env-file) ENVMODE="file"; TOKEN_FILE=$2; shift 2 ;;
      --token-env) ENVMODE="env"; shift ;;
      --) shift; REST=("$@"); break ;;
      *) refuse "unknown option: $1" ;;
    esac
  done
}

cmd_agent() {
  parse_common "$@"
  [ -d "$WORKDIR" ] || refuse "--workdir is not a directory"
  [ -f "$PROMPT" ] || refuse "--prompt-file not found"
  [ -n "$OUT" ] || refuse "--out is required"
  case "$MAX_TURNS$TIMEOUT" in ''|*[!0-9]*) refuse "--max-turns and --timeout must be whole numbers" ;; esac
  [ -z "${ANTHROPIC_API_KEY:-}" ] || refuse "ANTHROPIC_API_KEY is set. This course signs in with a subscription token."
  [ -n "$RESUME" ] && { case "$RESUME" in *[!A-Za-z0-9-]*) refuse "--resume must be a session id" ;; esac; }
  case "$ENVMODE" in
    env) [ -n "${CLAUDE_CODE_OAUTH_TOKEN:-}" ] || refuse "CLAUDE_CODE_OAUTH_TOKEN is not set in this environment"; TOKEN_ARGS=(-e CLAUDE_CODE_OAUTH_TOKEN) ;;
    *)   [ -f "$TOKEN_FILE" ] || refuse "token file not found: $TOKEN_FILE"; TOKEN_ARGS=(--env-file "$TOKEN_FILE") ;;
  esac
  docker image inspect "$IMAGE" >/dev/null 2>&1 || refuse "agent image '$IMAGE' not found. Build it: docker build -f factory/agent.Dockerfile -t $IMAGE ."
  mkdir -p "$OUT" || refuse "cannot create $OUT"
  OUT=$(cd "$OUT" && pwd -P); WORKDIR=$(cd "$WORKDIR" && pwd -P)
  cmd_up >/dev/null || exit 2

  # The agent's own state (its session transcript, for --resume) lives in a volume, not in /work.
  if ! docker volume inspect "$(state_vol)" >/dev/null 2>&1; then
    docker volume create "$(state_vol)" >/dev/null
    docker run --rm --user 0 --cap-drop ALL --cap-add CHOWN --entrypoint chown -v "$(state_vol):/s" "$IMAGE" 1001:1001 /s || refuse "cannot prepare the state volume"
  fi

  cname="$NAME-agent-$$-$(date +%s)"
  # shellcheck disable=SC2329
  cleanup() { docker rm -f "$cname" >/dev/null 2>&1; }
  trap cleanup EXIT
  trap 'echo "sandbox: interrupted, removing container" >&2; cleanup; exit 130' INT TERM
  local hard=() penv=(); while IFS= read -r l; do hard+=("$l"); done < <(hardening)
  while IFS= read -r l; do penv+=("$l"); done < <(proxy_env)
  docker run -d --init --name "$cname" --network "$(net_int)" "${hard[@]}" \
    -v "$(state_vol):/home/agent" \
    "${penv[@]}" -e HOME=/home/agent \
    "${TOKEN_ARGS[@]}" "$IMAGE" sleep infinity >/dev/null || refuse "could not start the container"
  copy_in "$cname" "$WORKDIR" || refuse "could not copy the work directory in"
  docker exec -w /work "$cname" sh -c 'git init -q && git add -A && git commit -q -m baseline' || refuse "could not make the baseline commit"
  local base; base=$(docker exec -w /work "$cname" git rev-parse HEAD)

  local args=(-p --output-format stream-json --verbose --max-turns "$MAX_TURNS" --permission-mode acceptEdits --allowedTools "$TOOLS" --include-hook-events)
  [ -z "$RESUME" ] || args+=(--resume "$RESUME")
  local start=$SECONDS timed_out=0
  docker exec -i -w /work "$cname" claude "${args[@]}" < "$PROMPT" > "$OUT/execution.jsonl" 2> "$OUT/agent.stderr" &
  local pid=$!
  while kill -0 "$pid" 2>/dev/null; do
    if [ $((SECONDS - start)) -ge "$TIMEOUT" ]; then timed_out=1; docker kill "$cname" >/dev/null 2>&1; break; fi
    sleep 1
  done
  wait "$pid" 2>/dev/null
  local wall=$((SECONDS - start))
  [ "$timed_out" -eq 0 ] || docker start "$cname" >/dev/null

  # The change leaves as a patch against the baseline (the output folder is never part of it).
  docker exec -w /work "$cname" sh -c "git add -A && git diff --cached --binary --no-color $base -- . ':!.factory-run'" > "$OUT/agent.patch"
  # An execution record in the shape the workflow's checks read: a JSON array of the messages.
  # shellcheck disable=SC2016
  docker exec -i "$cname" node -e 'const l=require("fs").readFileSync(0,"utf8").split("\n").filter(Boolean).map(x=>{try{return JSON.parse(x)}catch(e){return null}}).filter(Boolean);process.stdout.write(JSON.stringify(l))' < "$OUT/execution.jsonl" > "$OUT/execution.json"
  # shellcheck disable=SC2016
  docker exec -i "$cname" node -e 'const a=JSON.parse(require("fs").readFileSync(0,"utf8"));const r=a.filter(m=>m.type==="result").pop();process.stdout.write(r&&r.session_id?r.session_id:"")' < "$OUT/execution.json" > "$OUT/session_id"
  cmd_proxy_log > "$OUT/proxy-log.txt" 2>/dev/null
  printf '%s\n' "{\"wall_seconds\": $wall, \"timed_out\": $timed_out, \"max_turns\": $MAX_TURNS, \"timeout\": $TIMEOUT}" > "$OUT/sandbox-run.json"

  if [ -s "$OUT/agent.patch" ]; then
    # `git apply` refuses paths that leave the work tree or run through a symlink.
    git -C "$WORKDIR" apply --whitespace=nowarn "$OUT/agent.patch" || { echo "sandbox: the patch did not apply" >&2; exit 1; }
  fi
  echo "sandbox: agent finished in ${wall}s, patch $(wc -c < "$OUT/agent.patch" | tr -d ' ') bytes, session '$(cat "$OUT/session_id")'"
  [ "$timed_out" -eq 0 ] || exit 124
  [ -s "$OUT/execution.json" ] && jq -e '[.[]|select(.type=="result" and (.is_error|not))]|length>0' "$OUT/execution.json" >/dev/null 2>&1 || exit 1
  exit 0
}

# The checks on the agent's work: no network at all, no credential, no environment from here.
cmd_nonet() {
  parse_common "$@"
  [ -d "$WORKDIR" ] || refuse "--workdir is not a directory"
  [ ${#REST[@]} -gt 0 ] || refuse "no command after --"
  docker image inspect "$IMAGE" >/dev/null 2>&1 || refuse "agent image '$IMAGE' not found"
  WORKDIR=$(cd "$WORKDIR" && pwd -P)
  cname="$NAME-nonet-$$-$(date +%s)"
  # shellcheck disable=SC2329
  cleanup() { docker rm -f "$cname" >/dev/null 2>&1; }
  trap cleanup EXIT
  local hard=(); while IFS= read -r l; do hard+=("$l"); done < <(hardening)
  docker run -d --init --name "$cname" --network none "${hard[@]}" "$IMAGE" sleep infinity >/dev/null || refuse "could not start the container"
  copy_in "$cname" "$WORKDIR" || refuse "could not copy the work directory in"
  docker exec -w /work "$cname" "${REST[@]}" &
  local pid=$! start=$SECONDS
  while kill -0 "$pid" 2>/dev/null; do
    if [ $((SECONDS - start)) -ge "$TIMEOUT" ]; then docker kill "$cname" >/dev/null 2>&1; wait "$pid" 2>/dev/null; exit 124; fi
    sleep 0.2
  done
  wait "$pid"
  exit $?
}

# One container with the agent's hardening and network, running the probe file (see run-probes.sh).
cmd_probe() {
  local dir=$1; shift
  cmd_up >/dev/null || exit 2
  cname="$NAME-probe-$$"
  # shellcheck disable=SC2329
  cleanup() { docker rm -f "$cname" >/dev/null 2>&1; }
  trap cleanup EXIT
  local hard=() penv=(); while IFS= read -r l; do hard+=("$l"); done < <(hardening)
  while IFS= read -r l; do penv+=("$l"); done < <(proxy_env)
  docker run -d --init --name "$cname" --network "$(net_int)" "${hard[@]}" \
    "${penv[@]}" -e HOME=/tmp "$@" "$IMAGE" sleep infinity >/dev/null || refuse "could not start the probe container"
  copy_in "$cname" "$dir" || refuse "could not copy the probe in"
  docker exec -w /work "$cname" python "/work/${PROBE_SCRIPT:-probe.py}"
}

sub=${1:-}; [ $# -eq 0 ] || shift
case "$sub" in
  up) [ "${1:-}" != --name ] || { NAME=$2; }; cmd_up ;;
  down) [ "${1:-}" != --name ] || { NAME=$2; }; cmd_down ;;
  status) [ "${1:-}" != --name ] || { NAME=$2; }; cmd_status ;;
  proxy-log) [ "${1:-}" != --name ] || { NAME=$2; }; cmd_proxy_log ;;
  agent) cmd_agent "$@" ;;
  nonet) cmd_nonet "$@" ;;
  show-hardening) hardening ;;
  probe) cmd_probe "$@" ;;
  *) sed -n '2,22p' "${BASH_SOURCE[0]}" >&2; exit 2 ;;
esac
