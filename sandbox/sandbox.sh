#!/usr/bin/env bash
# sandbox.sh: run the agent, or the checks on its work, in a container that cannot reach the network
# except through one allowlisting proxy. Works on a laptop and on a GitHub-hosted runner. It needs
# Docker Engine 28 or newer, git, tar and jq. An older engine has no isolated gateway mode, so the
# script refuses to start there instead of running with less isolation.
#
#   sandbox.sh up|down|status|proxy-log  [--name N]
#   sandbox.sh proxy-log-save [--name N] --out FILE     the access log as a file; not saved if unreadable
#   sandbox.sh agent  --task T --workdir DIR --prompt-file F --out DIR [--inputs DIR] [--resume ID]
#                     [--max-turns N] [--timeout S] [--tools T] [--name N]
#                     [--env-file F | --token-env]
#                     [--telemetry] [--ledger F] [--ceiling TOKENS] [--task-ceiling TOKENS]
#                     [--breaker N] [--repeat N]
#   sandbox.sh end-task --task T [--name N]      delete the agent's saved state for this task
#   sandbox.sh nonet  --workdir DIR [--trusted DIR] [--timeout S] [--name N] -- COMMAND [ARGS...]
#   sandbox.sh probe  DIR ...            (see run-probes.sh)
#
# `agent` never changes --workdir. The change comes back as --out/agent.patch, which is hostile
# input: check it with factory/changed_paths.py --patch before anything applies it. --out must be
# outside --workdir. The files in --inputs (the ticket, gate output) appear in .factory-run/.
#
# What the agent container is:
#   an internal Docker network with isolated gateways: no route out and no address of the Docker
#   host on it. A proxy on that network is the only other container.
#   non-root user 1001, all capabilities dropped, no-new-privileges, pids/memory/CPU limits,
#   read-only root file system, tmpfs for /tmp and /work, no Docker socket, no host mounts.
#   The repository copy goes in through a tar pipe, and the change comes out as a patch.
# `nonet` is the same container with NO network at all and NO credential: for the gates that
# execute the agent's code. With --trusted, DIR/factory and DIR/pyproject.toml are copied to
# /trusted, which belongs to root, so the code under test cannot change them.
#
# Each task has its own state volume (the session that --resume continues). A call without
# --resume starts with an empty one; only a repair round of the same task uses it again.
#
# Exactly one credential, CLAUDE_CODE_OAUTH_TOKEN, reaches the agent's process, by name. With
# --env-file, this script takes that one line from the file and nothing else, and never prints
# it. The agent can read its own credential: the sandbox does not hide it. The CLI's web tools
# are switched off, because they can fetch pages from the vendor's servers, where this proxy sees
# nothing. That is a setting, not a wall: code in the container could call the API directly.
#
# Stop controls (Module 11), all outside the model, in factory/stop_controls.py next to this folder:
#   before the run   the kill switch (a file factory/STOP next to this folder, the file named by
#                    FACTORY_STOP_FILE, default ~/factory/STOP, or a non-empty FACTORY_KILL_SWITCH
#                    other than off), the circuit breaker (--breaker N failed calls in a row in the
#                    ledger, default 3, 0 = off) and the task's usage ceiling (--task-ceiling).
#   during the run   every 2 seconds: the kill-switch files, the run's own tokens from its stream
#                    (--ceiling) and the same tool error --repeat times (default 3). The wrapper
#                    kills the container; the model is not asked.
#   after the run    one line in the ledger (--ledger, FACTORY_LEDGER, default
#                    ~/factory/runs/ledger.jsonl): the run record of this call.
#
# Telemetry (--telemetry): a collector joins the agent's internal network as `otel` and nothing
# else, keeps only the allow-listed attributes (otel/collector.yaml), and writes files that land in
# --out/telemetry/. The CLI's content settings are switched off by name. Nothing is sent anywhere.
#
# Exit codes (agent): 0 completed, 1 agent error, no result or no patch, 124 timeout, 2 refused
# (including by a stop control before the run), 3 stopped by a stop control during the run.
set -u

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=images.env
. "$HERE/images.env"
NAME=${SANDBOX_NAME:-factory-sandbox}
IMAGE=${FACTORY_AGENT_IMAGE:-factory-agent}
TOKEN_FILE=${FACTORY_AGENT_ENV:-$HOME/factory/.agent.env}
GUARD="$HERE/../factory/stop_controls.py"
STOP_FILE=${FACTORY_STOP_FILE:-$HOME/factory/STOP}

refuse() { echo "sandbox: $*" >&2; exit 2; }
net_int() { echo "$NAME-int"; }
net_ext() { echo "$NAME-ext"; }
proxy_name() { echo "$NAME-proxy"; }
state_vol() { echo "$NAME-state-$TASK"; }
GATEWAY_MODE=com.docker.network.bridge.gateway_mode

# Changes when the images, the proxy's rules, this script or the folder they come from change.
config_id() { { echo "$HERE"; cat "$HERE/sandbox.sh" "$HERE/images.env" "$HERE/proxy/squid.conf" "$HERE/allowlist.txt"; } | git hash-object --stdin; }

check_engine() {
  docker info >/dev/null 2>&1 || refuse "Docker is not running"
  local version major
  version=$(docker version --format '{{.Server.Version}}' 2>/dev/null); major=${version%%.*}
  case "$major" in ''|*[!0-9]*) refuse "cannot read the Docker Engine version" ;; esac
  [ "$major" -ge 28 ] || refuse "this needs Docker Engine 28 or newer (found $version). Older engines cannot keep the Docker host off the agent's network."
}

check_network() {   # whoever made the network, it must be internal, isolated and ours alone
  local found member
  found=$(docker network inspect -f "{{.Internal}} {{index .Options \"${GATEWAY_MODE}_ipv4\"}} {{index .Options \"${GATEWAY_MODE}_ipv6\"}}" "$(net_int)")
  [ "$found" = "true isolated isolated" ] || refuse "$(net_int) is not an isolated internal network. Remove it (sandbox.sh down --name $NAME) and try again."
  for member in $(docker network inspect -f '{{range .Containers}}{{println .Name}}{{end}}' "$(net_int)"); do
    case "$member" in
      "$(proxy_name)"|"$NAME"-agent-*|"$NAME"-probe-*|"$NAME"-otel-*) ;;
      *) refuse "another container is on $(net_int). Remove it and try again." ;;
    esac
  done
}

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
  check_engine
  docker network inspect "$(net_int)" >/dev/null 2>&1 \
    || docker network create --internal -o "${GATEWAY_MODE}_ipv4=isolated" -o "${GATEWAY_MODE}_ipv6=isolated" "$(net_int)" >/dev/null \
    || refuse "cannot create the internal network"
  check_network
  docker network inspect "$(net_ext)" >/dev/null 2>&1 || docker network create "$(net_ext)" >/dev/null || refuse "cannot create the proxy's outer network"
  local want; want=$(config_id) || refuse "cannot read the proxy's configuration"
  if [ "$(docker inspect -f '{{.State.Running}} {{index .Config.Labels "factory.config"}}' "$(proxy_name)" 2>/dev/null)" != "true $want" ]; then
    docker rm -f "$(proxy_name)" >/dev/null 2>&1
    docker run -d --name "$(proxy_name)" --label "factory.config=$want" --network "$(net_ext)" --read-only \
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
  local volume
  for volume in $(docker volume ls -q --filter "label=factory.sandbox=$NAME"); do docker volume rm "$volume" >/dev/null 2>&1; done
  echo "sandbox: down"
}

cmd_status() {
  docker inspect -f 'proxy {{.Name}} running={{.State.Running}}' "$(proxy_name)" 2>&1
  docker network inspect -f 'network {{.Name}} internal={{.Internal}}' "$(net_int)" "$(net_ext)" 2>&1
}

cmd_proxy_log() { docker exec -u proxy "$(proxy_name)" cat /var/log/squid/access.log; }

# Save the proxy's access log as evidence. A log that cannot be read leaves NO file (an empty file
# reads as "nothing went out") and says so; an empty log says so too.
save_proxy_log() {  # file
  local file=$1 err
  err=$(mktemp)
  if ! cmd_proxy_log > "$file" 2> "$err"; then
    echo "sandbox: the proxy log could not be read: $(head -c 300 "$err" | tr '\n' ' ')" >&2
    rm -f "$file"
  elif [ ! -s "$file" ]; then
    echo "sandbox: the proxy log is empty: the proxy recorded no request" >&2
  fi
  rm -f "$err"
}

# --- copy a directory into /work of a running container (no .git, no output folder) ------------
copy_in() {  # container workdir
  COPYFILE_DISABLE=1 tar -C "$2" --exclude=./.git --exclude=./.venv --exclude=./factory/runs --exclude='./.factory-run/agent-*' -cf - . \
    | docker exec -i "$1" tar -x --warning=no-unknown-keyword -C /work
}

parse_common() {  # sets WORKDIR PROMPT OUT RESUME MAX_TURNS TIMEOUT TOOLS ENVMODE; rest in REST
  WORKDIR=""; PROMPT=""; OUT=""; RESUME=""; MAX_TURNS=25; TIMEOUT=600; TASK=""; INPUTS=""; TRUSTED=""
  TOOLS="Read,Edit,Write,Glob,Grep,Bash(uv run pytest:*)"; ENVMODE=""; REST=()
  TELEMETRY=0; LEDGER=${FACTORY_LEDGER:-$HOME/factory/runs/ledger.jsonl}; CEILING=0; TASK_CEILING=0
  BREAKER=3; REPEAT=3
  while [ $# -gt 0 ]; do
    case "$1" in
      --workdir) WORKDIR=$2; shift 2 ;;
      --prompt-file) PROMPT=$2; shift 2 ;;
      --out) OUT=$2; shift 2 ;;
      --task) TASK=$2; shift 2 ;;
      --inputs) INPUTS=$2; shift 2 ;;
      --trusted) TRUSTED=$2; shift 2 ;;
      --resume) RESUME=$2; shift 2 ;;
      --max-turns) MAX_TURNS=$2; shift 2 ;;
      --timeout) TIMEOUT=$2; shift 2 ;;
      --tools) TOOLS=$2; shift 2 ;;
      --name) NAME=$2; shift 2 ;;
      --env-file) ENVMODE="file"; TOKEN_FILE=$2; shift 2 ;;
      --token-env) ENVMODE="env"; shift ;;
      --telemetry) TELEMETRY=1; shift ;;
      --ledger) LEDGER=$2; shift 2 ;;
      --ceiling) CEILING=$2; shift 2 ;;
      --task-ceiling) TASK_CEILING=$2; shift 2 ;;
      --breaker) BREAKER=$2; shift 2 ;;
      --repeat) REPEAT=$2; shift 2 ;;
      --) shift; REST=("$@"); break ;;
      *) refuse "unknown option: $1" ;;
    esac
  done
}

# The tools the agent has, as bare names: "Bash(uv run pytest:*)" gives "Bash". The CLI's
# --allowedTools only auto-approves; --tools decides which built-in tools exist at all.
# Fails (prints nothing) for an empty list, an empty item or a name with any unusual character.
tool_names() {
  local stripped item names=() out=""
  case "$1" in *$'\n'*) return 1 ;; esac
  stripped=$(printf '%s' "$1" | sed 's/([^)]*)//g')
  IFS=, read -ra names <<<"$stripped"
  [ "${#names[@]}" -gt 0 ] || return 1
  for item in "${names[@]}"; do
    case "$item" in ''|*[!A-Za-z0-9_-]*) return 1 ;; esac
    case ",$out," in *",$item,"*) ;; *) out="${out:+$out,}$item" ;; esac
  done
  printf '%s' "$out"
}

check_task() { case "$TASK" in ''|*[!A-Za-z0-9-]*) refuse "--task is required: letters, digits and dashes (for example the ticket number)" ;; esac; }

cmd_end_task() {
  parse_common "$@"; check_task
  docker volume rm "$(state_vol)" >/dev/null 2>&1
  ! docker volume inspect "$(state_vol)" >/dev/null 2>&1 || refuse "could not delete the state of task $TASK"
  echo "sandbox: the state of task $TASK is gone"
}

# --- the stop controls (Module 11) ---------------------------------------------------------------
guard() { python3 -I "$GUARD" "$@"; }

kill_files() { printf '%s\n' --kill-file "$HERE/../factory/STOP" --kill-file "$STOP_FILE"; }

preflight() {   # refuse before anything starts: kill switch, circuit breaker, the task's ceiling
  command -v python3 >/dev/null 2>&1 || refuse "python3 is needed for the stop controls"
  [ -f "$GUARD" ] || refuse "the stop controls are missing: factory/stop_controls.py next to sandbox/"
  local kf=() verdict control
  while IFS= read -r l; do kf+=("$l"); done < <(kill_files)
  if ! verdict=$(guard preflight --task "$TASK" "${kf[@]}" --kill-switch "${FACTORY_KILL_SWITCH:-}" \
      --ledger "$LEDGER" --breaker "$BREAKER" --task-ceiling "$TASK_CEILING"); then
    control=$(jq -r '.control // "unknown"' <<<"$verdict" 2>/dev/null | tr _ ' ')
    refuse "stopped before the run by the ${control:-stop controls}: $(jq -r '.why // ""' <<<"$verdict" 2>/dev/null)"
  fi
}

# --- telemetry: a collector on the agent's network and nowhere else ------------------------------
cmd_otel_start() {
  OTEL_NAME="$NAME-otel-$$"; OTEL_VOL="$NAME-otel-$$"
  # Its size is bounded by the collector's own file rotation (otel/collector.yaml): a tmpfs volume
  # would be gone when the collector stops, before the files are copied out.
  docker volume create --label "factory.sandbox=$NAME" "$OTEL_VOL" >/dev/null || refuse "cannot create the telemetry volume"
  docker run --rm --user 0 --cap-drop ALL --cap-add CHOWN --entrypoint chown -v "$OTEL_VOL:/o" "$IMAGE" 10001:10001 /o \
    || refuse "cannot prepare the telemetry volume"
  docker run -d --name "$OTEL_NAME" --network "$(net_int)" --network-alias otel --read-only \
    --cap-drop ALL --security-opt no-new-privileges --pids-limit 100 --memory 256m \
    -v "$HERE/otel/collector.yaml:/etc/otelcol-contrib/config.yaml:ro" -v "$OTEL_VOL:/out" \
    "$OTEL_COLLECTOR_IMAGE" --config=/etc/otelcol-contrib/config.yaml >/dev/null || refuse "cannot start the telemetry collector"
}

otel_env() {    # for the agent's process only. Content and identity switched off by name.
  printf '%s\n' -e CLAUDE_CODE_ENABLE_TELEMETRY=1 -e CLAUDE_CODE_ENHANCED_TELEMETRY_BETA=1 \
    -e OTEL_METRICS_EXPORTER=otlp -e OTEL_LOGS_EXPORTER=otlp -e OTEL_TRACES_EXPORTER=otlp \
    -e OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf -e OTEL_EXPORTER_OTLP_ENDPOINT=http://otel:4318 \
    -e OTEL_METRIC_EXPORT_INTERVAL=5000 -e OTEL_LOGS_EXPORT_INTERVAL=2000 -e OTEL_TRACES_EXPORT_INTERVAL=2000 \
    -e OTEL_METRICS_INCLUDE_SESSION_ID=false -e OTEL_METRICS_INCLUDE_ACCOUNT_UUID=false \
    -e OTEL_LOG_USER_PROMPTS=0 -e OTEL_LOG_TOOL_DETAILS=0 -e OTEL_LOG_TOOL_CONTENT=0 \
    -e OTEL_LOG_ASSISTANT_RESPONSES=0 -e OTEL_LOG_RAW_API_BODIES=0 \
    -e "OTEL_RESOURCE_ATTRIBUTES=factory.task=$TASK" \
    -e NO_PROXY=localhost,127.0.0.1,::1,otel -e no_proxy=localhost,127.0.0.1,::1,otel
}

otel_wait() {   # from inside the agent's container: is the collector up?
  local _
  for _ in $(seq 1 40); do
    # shellcheck disable=SC2016
    docker exec "$1" node -e 'fetch("http://otel:13133").then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))' 2>/dev/null && return 0
    sleep 0.5
  done
  refuse "the telemetry collector did not start"
}

# Keep only the three plain files, none over 64 MiB: a link or a directory planted in the volume
# would otherwise be followed later by whatever reads this folder.
telemetry_sanitise() {
  local dir=$1
  [ -d "$dir" ] || return 0
  find "$dir" -mindepth 1 -maxdepth 1 ! -type f -exec rm -rf {} + 2>/dev/null
  find "$dir" -mindepth 1 -maxdepth 1 -type f \( -size +67108864c \
    -o ! \( -name traces.jsonl -o -name metrics.jsonl -o -name logs.jsonl \) \) -exec rm -f {} + 2>/dev/null
  return 0
}

otel_collect() {  # stop it gently (it flushes), copy its files out, remove it and its volume
  docker stop -t 10 "$OTEL_NAME" >/dev/null 2>&1
  mkdir -p "$OUT/telemetry"
  docker run --rm --network none --user 10001:10001 --cap-drop ALL -v "$OTEL_VOL:/o:ro" --entrypoint sh "$IMAGE" -c 'cd /o && tar -cf - --ignore-failed-read traces.jsonl metrics.jsonl logs.jsonl 2>/dev/null' \
    | tar -x -C "$OUT/telemetry" 2>/dev/null
  telemetry_sanitise "$OUT/telemetry"
  otel_remove
}

otel_remove() {
  [ -n "${OTEL_NAME:-}" ] || return 0
  docker rm -f "$OTEL_NAME" >/dev/null 2>&1
  docker volume rm "$OTEL_VOL" >/dev/null 2>&1
}

# Take the one named line out of the token file. Other lines are skipped, nothing is printed.
load_named_credential() {
  local line
  CLAUDE_CODE_OAUTH_TOKEN=""
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in CLAUDE_CODE_OAUTH_TOKEN=*) CLAUDE_CODE_OAUTH_TOKEN=${line#*=} ;; esac
  done < "$1"
  export CLAUDE_CODE_OAUTH_TOKEN
}

cmd_agent() {
  parse_common "$@"; check_task
  [ -d "$WORKDIR" ] || refuse "--workdir is not a directory"
  [ -f "$PROMPT" ] || refuse "--prompt-file not found"
  [ -n "$OUT" ] || refuse "--out is required"
  case "$MAX_TURNS$TIMEOUT" in ''|*[!0-9]*) refuse "--max-turns and --timeout must be whole numbers" ;; esac
  case "$CEILING$TASK_CEILING$BREAKER$REPEAT" in ''|*[!0-9]*) refuse "--ceiling, --task-ceiling, --breaker and --repeat must be whole numbers" ;; esac
  TOOL_NAMES=$(tool_names "$TOOLS") || refuse "--tools must be a comma-separated list of tool names, for example Read,Edit,Bash(uv run pytest:*). An empty or invalid list is refused, not replaced by the default."
  preflight
  [ -z "${ANTHROPIC_API_KEY:-}" ] || refuse "ANTHROPIC_API_KEY is set. This course signs in with a subscription token."
  [ -n "$RESUME" ] && { case "$RESUME" in *[!A-Za-z0-9-]*) refuse "--resume must be a session id" ;; esac; }
  case "$ENVMODE" in
    env) [ -n "${CLAUDE_CODE_OAUTH_TOKEN:-}" ] || refuse "CLAUDE_CODE_OAUTH_TOKEN is not set in this environment" ;;
    *)   [ -f "$TOKEN_FILE" ] || refuse "token file not found: $TOKEN_FILE"
         load_named_credential "$TOKEN_FILE"
         [ -n "$CLAUDE_CODE_OAUTH_TOKEN" ] || refuse "the token file has no CLAUDE_CODE_OAUTH_TOKEN line" ;;
  esac
  [ -z "$INPUTS" ] || [ -d "$INPUTS" ] || refuse "--inputs is not a directory"
  docker image inspect "$IMAGE" >/dev/null 2>&1 || refuse "agent image '$IMAGE' not found. Build it: docker build -f factory/agent.Dockerfile -t $IMAGE ."
  mkdir -p "$OUT" || refuse "cannot create $OUT"
  OUT=$(cd "$OUT" && pwd -P); WORKDIR=$(cd "$WORKDIR" && pwd -P)
  case "$OUT/" in "$WORKDIR"/*) refuse "--out must be outside --workdir" ;; esac
  rm -rf "$OUT/agent.patch" "$OUT/execution.json" "$OUT/session_id" "$OUT/stop.json" "$OUT/telemetry"
  cmd_up >/dev/null || exit 2

  # The agent's own state (its session, for --resume) lives in this task's volume, not in /work.
  if [ -n "$RESUME" ]; then
    docker volume inspect "$(state_vol)" >/dev/null 2>&1 || refuse "there is no saved state for task $TASK to resume"
  else
    docker volume rm "$(state_vol)" >/dev/null 2>&1
    ! docker volume inspect "$(state_vol)" >/dev/null 2>&1 || refuse "the state of task $TASK is in use"
    docker volume create --label "factory.sandbox=$NAME" "$(state_vol)" >/dev/null || refuse "cannot create the state volume"
    docker run --rm --user 0 --cap-drop ALL --cap-add CHOWN --entrypoint chown -v "$(state_vol):/s" "$IMAGE" 1001:1001 /s || refuse "cannot prepare the state volume"
  fi

  cname="$NAME-agent-$$-$(date +%s)"
  # shellcheck disable=SC2329
  cleanup() { docker rm -f "$cname" >/dev/null 2>&1; otel_remove; }
  trap cleanup EXIT
  trap 'echo "sandbox: interrupted, removing container" >&2; cleanup; exit 130' INT TERM
  [ "$TELEMETRY" -eq 0 ] || cmd_otel_start
  local hard=() penv=() tenv=() kf=(); while IFS= read -r l; do hard+=("$l"); done < <(hardening)
  [ "$TELEMETRY" -eq 0 ] || while IFS= read -r l; do tenv+=("$l"); done < <(otel_env)
  while IFS= read -r l; do kf+=("$l"); done < <(kill_files)
  while IFS= read -r l; do penv+=("$l"); done < <(proxy_env)
  docker run -d --init --name "$cname" --network "$(net_int)" "${hard[@]}" \
    -v "$(state_vol):/home/agent" \
    "${penv[@]}" -e HOME=/home/agent "$IMAGE" sleep infinity >/dev/null || refuse "could not start the container"
  copy_in "$cname" "$WORKDIR" || refuse "could not copy the work directory in"
  if [ -n "$INPUTS" ]; then
    COPYFILE_DISABLE=1 tar -C "$INPUTS" -cf - . \
      | docker exec -i "$cname" sh -c 'mkdir -p /work/.factory-run && tar -x --warning=no-unknown-keyword -C /work/.factory-run' \
      || refuse "could not copy the input files in"
  fi
  docker exec -w /work "$cname" sh -c 'git init -q && git add -A && git commit -q -m baseline' || refuse "could not make the baseline commit"
  [ "$TELEMETRY" -eq 0 ] || otel_wait "$cname"
  local base; base=$(docker exec -w /work "$cname" git rev-parse HEAD)

  local args=(-p --output-format stream-json --verbose --max-turns "$MAX_TURNS" --permission-mode acceptEdits --tools "$TOOL_NAMES" --allowedTools "$TOOLS" --disallowedTools "WebFetch,WebSearch" --include-hook-events)
  [ -z "$RESUME" ] || args+=(--resume "$RESUME")
  local start=$SECONDS timed_out=0 stopped=0 checked=$SECONDS rc
  # The credential is given to this one process, not to the container's own settings.
  docker exec -i -e CLAUDE_CODE_OAUTH_TOKEN ${tenv[@]+"${tenv[@]}"} -w /work "$cname" claude "${args[@]}" < "$PROMPT" > "$OUT/execution.jsonl" 2> "$OUT/agent.stderr" &
  local pid=$!
  while kill -0 "$pid" 2>/dev/null; do
    if [ $((SECONDS - start)) -ge "$TIMEOUT" ]; then timed_out=1; docker kill "$cname" >/dev/null 2>&1; break; fi
    if [ $((SECONDS - checked)) -ge 2 ]; then
      checked=$SECONDS; rc=0
      guard check --stream "$OUT/execution.jsonl" "${kf[@]}" --ceiling "$CEILING" --repeat "$REPEAT" > "$OUT/stop.check" 2>/dev/null || rc=$?
      if [ "$rc" -ne 0 ]; then
        # 3 is a control's decision. Anything else means the check itself failed: stop as well.
        [ "$rc" -eq 3 ] || printf '%s\n' '{"stop": true, "control": "guard_error", "why": "The stop controls could not run."}' > "$OUT/stop.check"
        mv "$OUT/stop.check" "$OUT/stop.json"; stopped=1; docker kill "$cname" >/dev/null 2>&1; break
      fi
    fi
    sleep 1
  done
  rm -f "$OUT/stop.check"
  local cli_rc=0
  wait "$pid" 2>/dev/null || cli_rc=$?
  local wall=$((SECONDS - start))
  [ "$timed_out" -eq 0 ] && [ "$stopped" -eq 0 ] || docker start "$cname" >/dev/null
  [ "$TELEMETRY" -eq 0 ] || otel_collect

  # The change leaves as a patch against the baseline. The agent could have changed this copy's git
  # settings, so how the patch looks proves nothing. The host judges it before applying it.
  # A container that was killed (timeout, or a stop control) lost /work with its tmpfs when it was
  # started again, so there is no patch to make: the run's work is not used.
  if [ "$timed_out" -eq 0 ] && [ "$stopped" -eq 0 ]; then
    docker exec -w /work "$cname" sh -c "git add -A && git diff --cached --binary --no-color $base -- . ':!.factory-run'" > "$OUT/agent.patch" \
      || { rm -f "$OUT/agent.patch"; echo "sandbox: no patch could be made" >&2; }
  else
    echo "sandbox: the container was stopped, so its work was discarded and no patch was made" >&2
  fi
  # An execution record in the shape the workflow's checks read: a JSON array of the messages.
  # shellcheck disable=SC2016
  docker exec -i "$cname" node -e 'const l=require("fs").readFileSync(0,"utf8").split("\n").filter(Boolean).map(x=>{try{return JSON.parse(x)}catch(e){return null}}).filter(Boolean);process.stdout.write(JSON.stringify(l))' < "$OUT/execution.jsonl" > "$OUT/execution.json"
  # shellcheck disable=SC2016
  local session
  session=$(docker exec -i "$cname" node -e 'const a=JSON.parse(require("fs").readFileSync(0,"utf8"));const r=a.filter(m=>m.type==="result").pop();process.stdout.write(r&&r.session_id?String(r.session_id):"")' < "$OUT/execution.json")
  case "$session" in *[!A-Za-z0-9-]*) session="" ;; esac   # the agent can influence this text
  [ ${#session} -le 64 ] || session=""
  printf '%s' "$session" > "$OUT/session_id"
  save_proxy_log "$OUT/proxy-log.txt"
  printf '%s\n' "{\"wall_seconds\": $wall, \"timed_out\": $timed_out, \"stopped\": $stopped, \"max_turns\": $MAX_TURNS, \"timeout\": $TIMEOUT}" > "$OUT/sandbox-run.json"

  local code=0
  if [ "$timed_out" -ne 0 ]; then code=124
  elif [ "$stopped" -ne 0 ]; then code=3
  elif [ ! -f "$OUT/agent.patch" ]; then code=1
  elif [ "$cli_rc" -ne 0 ]; then code=1   # the CLI's own exit status: the stream is written inside the sandbox
  elif ! { [ -s "$OUT/execution.json" ] && jq -e '[.[]|select(.type=="result")]|last|(.is_error==false and ((.subtype // "")|startswith("error")|not))' "$OUT/execution.json" >/dev/null 2>&1; }; then code=1   # only the LAST result line counts
  fi
  local commit; commit=$(git -C "$WORKDIR" rev-parse HEAD 2>/dev/null || true)
  guard append --ledger "$LEDGER" --task "$TASK" --out "$OUT" --exit-code "$code" --commit "$commit" \
    || echo "sandbox: the run record could not be written to the ledger" >&2
  case "$code" in
    124) echo "sandbox: timed out after ${wall}s" ;;
    3) echo "sandbox: stopped after ${wall}s by the $(jq -r '.control' "$OUT/stop.json" | tr _ ' '): $(jq -r '.why // ""' "$OUT/stop.json")" ;;
    *) [ ! -f "$OUT/agent.patch" ] || echo "sandbox: agent finished in ${wall}s, patch $(wc -c < "$OUT/agent.patch" | tr -d ' ') bytes (not applied)" ;;
  esac
  exit "$code"
}

# The checks on the agent's work: no network at all, no credential, no environment from here.
cmd_nonet() {
  parse_common "$@"
  [ -d "$WORKDIR" ] || refuse "--workdir is not a directory"
  [ ${#REST[@]} -gt 0 ] || refuse "no command after --"
  docker image inspect "$IMAGE" >/dev/null 2>&1 || refuse "agent image '$IMAGE' not found"
  WORKDIR=$(cd "$WORKDIR" && pwd -P)
  local mount=()
  if [ -n "$TRUSTED" ]; then
    { [ -d "$TRUSTED/factory" ] && [ -f "$TRUSTED/pyproject.toml" ]; } || refuse "--trusted must hold factory/ and pyproject.toml"
    mount=(--tmpfs "/trusted:rw,size=32m,mode=0755")
  fi
  cname="$NAME-nonet-$$-$(date +%s)"
  # shellcheck disable=SC2329
  cleanup() { docker rm -f "$cname" >/dev/null 2>&1; }
  trap cleanup EXIT
  local hard=(); while IFS= read -r l; do hard+=("$l"); done < <(hardening)
  docker run -d --init --name "$cname" --network none "${hard[@]}" ${mount[@]+"${mount[@]}"} "$IMAGE" sleep infinity >/dev/null || refuse "could not start the container"
  copy_in "$cname" "$WORKDIR" || refuse "could not copy the work directory in"
  if [ -n "$TRUSTED" ]; then
    # Written by root before any of the code under test starts; that code runs as user 1001.
    # Files only: the copy's folders are read-only, and tar could not unpack files into those.
    (cd "$TRUSTED" && find factory pyproject.toml -type f ! -path '*/__pycache__/*' ! -path 'factory/runs/*' -print0 \
      | COPYFILE_DISABLE=1 tar --null -T - -cf -) \
      | docker exec -i --user 0 "$cname" tar -x --no-same-owner --warning=no-unknown-keyword -C /trusted \
      || refuse "could not copy the trusted scripts in"
  fi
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
  proxy-log-save)
    [ "${1:-}" != --name ] || { NAME=$2; shift 2; }
    [ "${1:-}" = --out ] && [ -n "${2:-}" ] || { echo "usage: proxy-log-save [--name N] --out FILE" >&2; exit 2; }
    save_proxy_log "$2" ;;
  agent) cmd_agent "$@" ;;
  end-task) cmd_end_task "$@" ;;
  nonet) cmd_nonet "$@" ;;
  show-hardening) hardening ;;
  telemetry-sanitise) telemetry_sanitise "${1:?folder}" ;;
  probe) cmd_probe "$@" ;;
  *) sed -n '2,20p' "${BASH_SOURCE[0]}" >&2; exit 2 ;;
esac
