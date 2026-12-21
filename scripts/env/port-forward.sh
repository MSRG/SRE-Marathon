#!/usr/bin/env bash
# Start, stop, or report the kubectl port-forwards for an episode and for an observer.
# Usage:
#   scripts/env/port-forward.sh start
#   scripts/env/port-forward.sh stop
#   scripts/env/port-forward.sh status
set -euo pipefail

STATE_DIR="${TMPDIR:-/tmp}/sre-marathon-port-forwards"
mkdir -p "$STATE_DIR"

# name · namespace · service · local port · target port
SESSIONS=(
  "frontend     mirage-routing mirage-site-router            8080  8080"
  "prometheus   observe-agent  agent-prometheus-server       9090  80"
  "jaeger       observe-agent  jaeger-query                  16686 16686"
  "loki         observe-agent  loki-gateway                  3100  80"
  "alertmanager observe-agent  agent-prometheus-alertmanager 9093  9093"
  "ob-frontend  online-boutique-a frontend                     8090  80"
  "tt-dashboard train-ticket-b   ts-ui-dashboard              8091  8080"
  "ob-frontend-b online-boutique-b frontend                  8092  80"
  "tt-dashboard-a train-ticket-a ts-ui-dashboard             8093  8080"
)

# On kubeadm, also forward the per-site router listeners to localhost 8081 and 8082.
if [[ "${MARATHON_ENV:-kind}" == "kubeadm" ]]; then
  SESSIONS+=(
    "site-z-a     mirage-routing mirage-site-router            8081  8081"
    "site-z-b     mirage-routing mirage-site-router            8082  8082"
  )
fi

# True when pid is this forward: its command line names this service and local:target port.
is_our_forward() {
  local pid="$1" service="$2" local_port="$3" target_port="$4" cmdline
  [[ "$pid" =~ ^[1-9][0-9]*$ ]] || return 1
  # ps -ww keeps the full command line.
  cmdline="$(ps -ww -o command= -p "$pid" 2>/dev/null)" || return 1
  [[ "$cmdline" == *port_forward_supervisor.py*" ${service} ${local_port} ${target_port}" ]]
}

supervisor_pid() {
  local pid_file="$1"
  [[ -f "$pid_file" ]] || return 1
  local pid
  pid="$(head -n 1 "$pid_file")"
  [[ "$pid" =~ ^[1-9][0-9]*$ ]] || return 1
  printf '%s\n' "$pid"
}

# Success when 127.0.0.1:$1 accepts a TCP connection within 0.5s.
port_open() {
  python3 -c 'import socket, sys
sock = socket.socket()
sock.settimeout(0.5)
try:
    sock.connect(("127.0.0.1", int(sys.argv[1])))
except OSError:
    sys.exit(1)
finally:
    sock.close()
' "$1"
}

# Poll the local port 20 times, 0.25s apart: 5 seconds until it accepts TCP.
wait_for_port() {
  local port="$1" attempt
  for attempt in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
    if port_open "$port"; then
      return 0
    fi
    sleep 0.25
  done
  return 1
}

start_port_forward() {
  local name="$1"
  local namespace="$2"
  local service="$3"
  local local_port="$4"
  local target_port="$5"
  local pid_file="$STATE_DIR/${name}.pid"
  local log_file="$STATE_DIR/${name}.log"

  # Skip a session whose namespace is not on the cluster.
  if ! kubectl get namespace "$namespace" >/dev/null 2>&1; then
    echo "${name}: namespace ${namespace} absent, skipped"
    return 0
  fi

  local existing=""
  existing="$(supervisor_pid "$pid_file" || true)"
  if [[ -n "$existing" ]] && is_our_forward "$existing" "$service" "$local_port" "$target_port"; then
    if port_open "$local_port"; then
      echo "${name}: already running (pid ${existing})"
      return 0
    fi
    echo "${name}: supervisor ${existing} is up; waiting for localhost:${local_port}"
  else
    local child
    echo "${name}: starting ${namespace}/${service} on localhost:${local_port}"
    python3 "$(dirname "$0")/port_forward_supervisor.py" \
      "$pid_file" "$log_file" "$namespace" "$service" "$local_port" "$target_port" \
      >/dev/null 2>&1 &
    child=$!
    disown "$child" 2>/dev/null || true
  fi

  if wait_for_port "$local_port"; then
    echo "${name}: ready"
    return 0
  fi
  if [[ -n "${child:-}" ]]; then
    if [[ "$(ps -o pgid= -p "$child" 2>/dev/null | tr -d ' ')" == "$child" ]]; then
      kill -- "-$child" 2>/dev/null || true
    else
      kill "$child" 2>/dev/null || true
    fi
    rm -f "$pid_file"
  fi
  echo "${name}: failed; localhost:${local_port} is not accepting connections; see $log_file" >&2
  return 1
}

stop_port_forward() {
  local name="$1" service="$3" local_port="$4" target_port="$5"
  local pid_file="$STATE_DIR/${name}.pid"
  if [[ ! -f "$pid_file" ]]; then
    echo "${name}: no pid file"
    return 0
  fi

  local pid=""
  pid="$(supervisor_pid "$pid_file" || true)"
  if [[ -n "$pid" ]] && is_our_forward "$pid" "$service" "$local_port" "$target_port"; then
    # Kill the supervisor's process group when its pgid is its own pid.
    local target="-$pid"
    [[ "$(ps -o pgid= -p "$pid" 2>/dev/null | tr -d ' ')" == "$pid" ]] || target="$pid"
    if kill -- "$target" 2>/dev/null; then
      echo "${name}: stopped"
    else
      echo "${name}: exited between the check and the kill"
    fi
  else
    echo "${name}: not running"
  fi
  rm -f "$pid_file"
}

show_status() {
  local name="$1" service="$3" local_port="$4" target_port="$5"
  local pid_file="$STATE_DIR/${name}.pid"
  local pid=""
  pid="$(supervisor_pid "$pid_file" || true)"
  if [[ -n "$pid" ]] && is_our_forward "$pid" "$service" "$local_port" "$target_port" && port_open "$local_port"; then
    echo "${name}: running (pid ${pid})"
    return 0
  fi
  echo "${name}: stopped"
}

for_each_session() {
  local action="$1" session
  for session in "${SESSIONS[@]}"; do
    # shellcheck disable=SC2086 # the session row is a deliberate word-split argument list
    "$action" $session
  done
}

usage() {
  cat <<'EOF'
Usage:
  scripts/env/port-forward.sh start   Start every port-forward session
  scripts/env/port-forward.sh stop    Stop every port-forward session
  scripts/env/port-forward.sh status  Show status for every session
EOF
}

case "${1:-start}" in
  start)
    for_each_session start_port_forward
    cat <<'EOF'

Open:
  http://127.0.0.1:8080   both sites, round-robin; header X-MIRAGE-SITE: z-a|z-b pins one
  http://127.0.0.1:9090   Prometheus
  http://127.0.0.1:16686  Jaeger
  http://127.0.0.1:3100   Loki (HTTP API only, no UI)
  http://127.0.0.1:9093   Alertmanager
  http://127.0.0.1:8090   Online Boutique frontend (single site, when deployed)
  http://127.0.0.1:8091   Train Ticket dashboard (single site, when deployed)
  http://127.0.0.1:8081   site z-a  ·  http://127.0.0.1:8082   site z-b
            kind: the cluster's own extraPortMappings. kubeadm: sessions started above.
            Either way these are the URLs an episode config names as frontend_url.
            NodePort 30081 / 30082 on any node IP also answers on kubeadm.
EOF
    ;;
  stop)
    for_each_session stop_port_forward
    ;;
  status)
    for_each_session show_status
    ;;
  *)
    usage
    exit 1
    ;;
esac
