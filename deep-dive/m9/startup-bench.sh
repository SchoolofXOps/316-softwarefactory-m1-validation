#!/usr/bin/env bash
# startup-bench.sh [N]: how long does it take to start something and run one trivial command in it?
#   process            python as an ordinary process of this machine
#   default container  `docker run --rm IMAGE python -c pass`, nothing else set
#   hardened container the same with the sandbox's flags (non-root, no capabilities, read-only root,
#                      tmpfs) on a plain internal network. sandbox/sandbox.sh also switches on
#                      isolated gateways, which this does not measure
#   gVisor / microVM   only if the Docker engine ALREADY has such a runtime registered. This script
#                      installs and changes nothing; if there is none it says so and measures nothing.
# Prints the median and the range of N runs, in milliseconds. Needs the factory-agent image.
set -u
N=${1:-10}
IMAGE=${FACTORY_AGENT_IMAGE:-factory-agent}
NET=startup-bench-int-$$
trap 'docker network rm "$NET" >/dev/null 2>&1' EXIT
PY=$(uv run --frozen python -c 'import sys;print(sys.executable)')   # uv's Python, started directly so uv's own start time is not counted
now_ms() { "$PY" -c 'import time;print(int(time.monotonic()*1000))'; }
bench() {  # label, command...
  local label=$1; shift; local samples=() s e
  "$@" >/dev/null 2>&1   # one warm-up run, not counted
  for _ in $(seq 1 "$N"); do s=$(now_ms); "$@" >/dev/null 2>&1; e=$(now_ms); samples+=($((e - s))); done
  printf '%s\n' "${samples[@]}" | sort -n | awk -v l="$label" -v n="$N" '{a[NR]=$1} END {printf "%-22s median %5d ms   min %5d   max %5d   (n=%d)\n", l, a[int((n+1)/2)], a[1], a[n], n}'
}
echo "engine: $(docker info --format '{{.OperatingSystem}}, server {{.ServerVersion}}, runtimes: {{range $k, $v := .Runtimes}}{{$k}} {{end}}')"
bench "process" "$PY" -c pass
bench "default container" docker run --rm "$IMAGE" python -c pass
docker network create --internal "$NET" >/dev/null
bench "hardened container" docker run --rm --network "$NET" --user 1001:1001 --cap-drop ALL \
  --security-opt no-new-privileges --read-only --pids-limit 512 --memory 3g --cpus 2 \
  --tmpfs /tmp:rw,size=512m,uid=1001,gid=1001 --tmpfs /work:rw,size=2g,uid=1001,gid=1001 "$IMAGE" python -c pass
for rt in runsc kata kata-runtime; do
  if docker info --format '{{range $k, $v := .Runtimes}}{{$k}} {{end}}' | tr ' ' '\n' | grep -qx "$rt"; then
    bench "container, runtime $rt" docker run --rm --runtime "$rt" "$IMAGE" python -c pass
  fi
done
docker info --format '{{range $k, $v := .Runtimes}}{{$k}} {{end}}' | tr ' ' '\n' | grep -qxE 'runsc|kata|kata-runtime' \
  || echo "gVisor / microVM: not measured (no such runtime is registered with this engine; nothing was installed)"
