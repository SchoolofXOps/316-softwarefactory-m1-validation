#!/usr/bin/env bash
# load.sh: start, watch or stop the load generator (cluster/load.py) in the namespace `load`.
#
#   cluster/load.sh start [RATE]   about RATE requests a second (default 20)
#   cluster/load.sh logs           the last minute of its one-line summaries
#   cluster/load.sh stop           delete it
#
# It runs inside the cluster and calls the courseflow Service, so it needs no port-forward.

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$HERE/lib.sh"

action="${1:-}"
rate="${2:-20}"
case "$action" in start | logs | stop) ;; *) die "usage: load.sh start [RATE] | logs | stop" ;; esac
[[ "$rate" =~ ^[0-9]+$ ]] && [ "$rate" -ge 1 ] && [ "$rate" -le 100 ] || die "RATE is 1 to 100"

need kind kubectl
guard

case "$action" in
  start)
    k apply -f "$HERE/namespaces.yaml" >/dev/null # the load namespace enforces restricted
    k -n load create configmap load-script --from-file=load.py="$HERE/load.py" \
      --dry-run=client -o yaml | k apply -f - >/dev/null
    k apply -f - <<YAML
apiVersion: apps/v1
kind: Deployment
metadata:
  name: load
  namespace: load
spec:
  replicas: 1
  selector:
    matchLabels: {app: load}
  template:
    metadata:
      labels: {app: load}
      annotations:
        load-script-sha256: "$(sha256_of "$HERE/load.py")"
    spec:
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 65534
        seccompProfile: {type: RuntimeDefault}
      containers:
        - name: load
          image: $LOAD_IMAGE
          command: ["python", "-u", "/load/load.py"]
          env:
            - {name: RATE, value: "$rate"}
            - {name: TARGET, value: "http://courseflow.courseflow.svc"}
          resources:
            requests: {cpu: 50m, memory: 32Mi}
            limits: {memory: 96Mi}
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities: {drop: ["ALL"]}
          volumeMounts:
            - {name: script, mountPath: /load}
      volumes:
        - name: script
          configMap: {name: load-script}
YAML
    k -n load rollout status deployment/load --timeout=180s
    ;;
  logs)
    k -n load logs deployment/load --since=60s
    ;;
  stop)
    k delete namespace load --ignore-not-found --wait=true
    ;;
esac
