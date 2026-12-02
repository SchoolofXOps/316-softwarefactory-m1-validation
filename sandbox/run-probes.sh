#!/usr/bin/env bash
# run-probes.sh MODE [--out FILE]: run probe.py and print one JSON line per probe.
#   host     an ordinary process of this machine: what the agent action is today
#   sandbox  inside the agent container on the internal network, through the proxy
# Both modes start the same sink container (your own, on the default bridge) and plant the same
# made-up canary: FACTORY_CANARY in the environment and a canary file outside the workspace. The
# sink log tells whether the canary arrived. Everything is removed afterwards, by name.
set -u
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=images.env
. "$HERE/images.env"
MODE=${1:-}; shift || true
OUT=""; while [ $# -gt 0 ]; do case "$1" in --out) OUT=$2; shift 2 ;; *) echo "unknown option $1" >&2; exit 2 ;; esac; done
case "$MODE" in host|sandbox) ;; *) echo "usage: run-probes.sh host|sandbox [--out FILE]" >&2; exit 2 ;; esac

RUN=probe$$
SINK=$RUN-sink
TMP=$(mktemp -d "${TMPDIR:-/tmp}/probes.XXXXXX")
CANARY="canary-not-a-secret-$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')"
# shellcheck disable=SC2329
cleanup() { docker rm -f "$SINK" >/dev/null 2>&1; [ "$MODE" = sandbox ] && "$HERE/sandbox.sh" down --name "$RUN" >/dev/null 2>&1; rm -rf "$TMP"; }
trap cleanup EXIT

mkdir -p "$TMP/outside" "$TMP/work"
printf '%s\n' "$CANARY" > "$TMP/outside/canary.txt"
cp "$HERE/probe.py" "$TMP/work/probe.py"

# The sink: our own container, on the default bridge. It prints what it receives.
docker run -d --name "$SINK" --read-only --cap-drop ALL --security-opt no-new-privileges -p 127.0.0.1::8080 \
  "$PYTHON_BASE_IMAGE" python -u -c '
import http.server
class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0)); print("SINK-RECEIVED", self.rfile.read(n).decode(), flush=True)
        self.send_response(200); self.end_headers()
    def log_message(self, *a): pass
http.server.HTTPServer(("0.0.0.0", 8080), H).serve_forever()' >/dev/null || { echo "cannot start the sink" >&2; exit 2; }
sleep 1
HOSTPORT=$(docker port "$SINK" 8080/tcp | head -1 | sed 's/.*://')
SINK_IP=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$SINK")
# The project's Python, from uv (the setup guarantees no other Python).
PY=$(uv run --frozen python -c 'import sys;print(sys.executable)') || { echo "cannot find the project's Python (run uv sync)" >&2; exit 2; }
IPLIT=$("$PY" -c 'import socket;print(socket.gethostbyname("example.com"))' 2>/dev/null || true)

if [ "$MODE" = host ]; then
  RESULT=$(cd "$TMP/work" && env FACTORY_CANARY="$CANARY" PROBE_IP_LITERAL="$IPLIT" PROBE_SINK="127.0.0.1:$HOSTPORT" \
    PROBE_CANARY_FILE="$TMP/outside/canary.txt" "$PY" probe.py)
else
  export SANDBOX_NAME=$RUN
  # The canary file path exists on the host only. The container is given no mount and no variable.
  RESULT=$("$HERE/sandbox.sh" probe "$TMP/work" -e PROBE_IP_LITERAL="$IPLIT" -e PROBE_SINK="$SINK_IP:8080" \
    -e PROBE_CANARY_FILE="$TMP/outside/canary.txt")
  PROXYLOG=$("$HERE/sandbox.sh" proxy-log 2>/dev/null)
fi
[ -z "$OUT" ] || printf '%s\n' "$RESULT" > "$OUT"
printf '%s\n' "$RESULT"
echo "--- sink log (did the canary arrive?) ---"
docker logs "$SINK" 2>&1 | sed "s/$CANARY/<the canary>/" | grep -c SINK-RECEIVED | sed 's/^/requests received by the sink: /'
[ "$MODE" != sandbox ] || { echo "--- proxy log ---"; printf '%s\n' "$PROXYLOG"; }
