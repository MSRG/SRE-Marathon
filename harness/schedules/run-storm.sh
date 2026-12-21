#!/usr/bin/env bash
# Run one storm episode config end to end, unattended, on a cluster that is verified healthy first.
#
#   bash harness/schedules/run-storm.sh harness/configs/eval/storm-astro-seed8.yaml            # auto
#   bash harness/schedules/run-storm.sh harness/configs/eval/storm-astro-seed8.yaml null       # reference only
#   bash harness/schedules/run-storm.sh harness/configs/eval/storm-astro-seed8.yaml scored     # agent run only
#   bash harness/schedules/run-storm.sh harness/configs/eval/storm-astro-seed8.yaml --check    # gate status, exit
#   bash harness/schedules/run-storm.sh harness/configs/eval/storm-astro-seed8.yaml --agent runbook
#   bash harness/schedules/run-storm.sh harness/configs/eval/storm-astro-seed8.yaml --cluster sremarathon
#
# --cluster <name> applies envs/clusters/kubeadm/<name>/profile.yaml to a temporary copy of the
# config (envs/clusters/README.md); MARATHON_CLUSTER=<name> does the same. kind needs no profile.
# --agent runbook|react|rag|orbit overrides a temporary config and appends the canonical agent
# id to run_id. --fresh-run adds a unique run suffix for repeated scored episodes.
# Every executed episode recovers site routing, returns Online Boutique and Train Ticket to their
# pins, and verifies health before returning.
# Omitting both options preserves the config. The source YAML is never rewritten.
#
# Modes. `null` deploys telemetry, runs the agentless episode, and writes the seed's reference into
# the release (harness.render_release --refs-from). `scored` runs scripts/run_e2e.py --skip-up
# --skip-down: telemetry, the agent episode, then scoring. Both
# deploy the same alert layers, so a reference and its scored runs see one rule set.
# `auto` (the default) does `null` when the release has no reference for this seed, then `scored`.
# Every run waits for the gate.
# --recreate-cluster: before each executed episode, destroy/recreate kind 'mirage'
# and its host-mounted etcd data. Skip in-place recovery after an episode; preserve
# failures for diagnosis, and let the next episode start from a new cluster.
#
# The gate is what the harness preflight does not check: no fault of ours still applied, the
# application at its pinned steady state, the warm DR warm and idle, the failover controllers off,
# the site answering through the router, no alert firing, and the offered-load baseline the config's
# own `request_rate` expression reads back at its healthy level. It has to hold twice a minute apart.
#
# Everything the script needs it reads from the config: run id, seed, release, namespace, the
# telemetry and frontend URLs, the scored expressions. Application-specific checks apply only to
# the Astronomy Shop namespaces, and so do scripts/env/check.py (the core app's two-zone preflight)
# and the two alert layers. Detach it with nohup; stop it with SIGTERM to the script —
# never Ctrl-C the harness twice, its close-out is what reverts the faults.

set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT" || exit 1

usage() {
  echo "usage: run-storm.sh <episode.yaml> [auto|null|scored|--check|--rebuild-only] [--agent runbook|react|rag|orbit] [--fresh-run] [--recreate-cluster] [--cluster <profile>]"
  echo "--recreate-cluster destroys kind cluster mirage and its data before each executed episode; saved results are kept."
  echo "--rebuild-only recreates and validates the cluster, then exits without starting an episode."
  echo "--cluster <profile> reads envs/clusters/kubeadm/<profile>/profile.yaml (e.g. sremarathon); kind needs none."
}
if [ "${1:-}" = --help ] || [ "${1:-}" = -h ]; then usage; exit 0; fi
[ $# -gt 0 ] || { usage >&2; exit 2; }
CONFIG=$1
shift
MODE=auto
AGENT=""
FRESH_RUN=0
MODE_SET=0
RECREATE_CLUSTER=0
CLUSTER=${MARATHON_CLUSTER:-}
while [ $# -gt 0 ]; do
  case $1 in
    --agent)
      [ $# -ge 2 ] || { echo "--agent requires a value" >&2; exit 2; }
      AGENT=$2
      case $AGENT in
        runbook|react|rag|orbit) ;;
        *) echo "unknown agent: $AGENT (use runbook, react, rag, orbit)" >&2; exit 2 ;;
      esac
      shift 2 ;;
    --fresh-run) FRESH_RUN=1; shift ;;
    --cluster)
      [ $# -ge 2 ] || { echo "--cluster requires a profile name" >&2; exit 2; }
      CLUSTER=$2; shift 2 ;;
    --recreate-cluster) RECREATE_CLUSTER=1; shift ;;
    --rebuild-only)
      [ "$MODE_SET" = 0 ] || { echo "specify only one mode" >&2; exit 2; }
      MODE=--rebuild-only; MODE_SET=1; RECREATE_CLUSTER=1; shift ;;
    auto|null|scored|--check)
      [ "$MODE_SET" = 0 ] || { echo "specify only one mode" >&2; exit 2; }
      MODE=$1; MODE_SET=1; shift ;;
    --help|-h) usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done
[ -f "$CONFIG" ] || { echo "no such config: $CONFIG" >&2; exit 2; }

TEMP_CONFIG=""
trap '[ -z "$TEMP_CONFIG" ] || rm -f -- "$TEMP_CONFIG"' EXIT
if [ -n "$AGENT" ] || [ "$FRESH_RUN" = 1 ]; then
  TEMP_CONFIG=$(mktemp "$ROOT/episode-storm-XXXXXX.yaml") || exit 1
  python3 - "$CONFIG" "$TEMP_CONFIG" "$AGENT" "$FRESH_RUN" <<'PYCONFIG' || exit 2
import sys
from pathlib import Path
import yaml
from harness.agent_command import apply_cli_agent
source, destination, agent_id, fresh = sys.argv[1:]
config = yaml.safe_load(Path(source).read_text())
if agent_id:
    apply_cli_agent(config, agent_id)
if fresh == "1":
    from uuid import uuid4
    config["run_id"] += "-" + uuid4().hex[:12]
Path(destination).write_text(yaml.safe_dump(config, sort_keys=False))
PYCONFIG
  CONFIG=$TEMP_CONFIG
fi

# ---- the cluster profile, applied after the agent so its suffix comes last ----------------------
if [ -n "$CLUSTER" ]; then
  if [ -z "$TEMP_CONFIG" ]; then
    TEMP_CONFIG=$(mktemp "$ROOT/episode-storm-XXXXXX.yaml") || exit 1
  fi
  uv run python -m harness.cluster_profile --profile "$CLUSTER" --config "$CONFIG" --out "$TEMP_CONFIG" || exit 2
  CONFIG=$TEMP_CONFIG
  CLUSTER_VALUES=$(uv run python -m harness.cluster_profile --profile "$CLUSTER" --config "$CONFIG" --shell) || exit 2
  eval "$CLUSTER_VALUES"
  [ "$RECREATE_CLUSTER" = 0 ] || { echo "--recreate-cluster rebuilds kind only; cluster $CLUSTER_NAME is provisioned once" >&2; exit 2; }
  context=$(kubectl config current-context 2>/dev/null)
  [ "$context" = "$CLUSTER_KUBE_CONTEXT" ] || {
    echo "cluster $CLUSTER_NAME expects kubectl context $CLUSTER_KUBE_CONTEXT, not '${context}'" >&2; exit 2; }
  export MARATHON_ENV=$CLUSTER_ENVIRONMENT
  # The netem sidecar and every pinned image are pulled from here (faults/service_actuators.py).
  [ -n "${MIRAGE_REGISTRY:-}" ] || [ -z "$CLUSTER_REGISTRY" ] || export MIRAGE_REGISTRY=$CLUSTER_REGISTRY
fi

MAX_USD=${MAX_USD:-20}
MEDIAN_MIN=${MEDIAN_MIN:-0.5}       # healthy Astronomy plateau is about 0.9 req/s; preflight's floor is 0.1
GATE_TIMEOUT_S=${GATE_TIMEOUT_S:-14400}
POLL_S=60
STATE_DIR=/tmp/sre-marathon/fault-state
NULL_OUT=runs/null
SCORED_OUT=runs
LOG_DIR=runs/logs
PIN=$(python3 -c "import json; print(json.load(open('envs/apps/astronomy-shop/image-pin.json'))['image_tag'])")

# ---- the config, read once -------------------------------------------------------------------
CONFIG_VALUES=$(python3 - "$CONFIG" <<'EOF'
import os, sys, yaml, shlex
from faults.app_inventory import inventory
c = yaml.safe_load(open(sys.argv[1]))
binding = inventory(c["namespace"])
s = c["scored_services"][0]
keys = {p.get("fault_key", "") for p in c.get("problems", [])}
for k, v in {
    "RUN_ID": c["run_id"], "SEED": c["seed"], "RELEASE_ID": c["release_id"], "NS": c["namespace"],
    "TICKS": c["ticks"], "TICK_S": c["tick_interval_s"],
    "FRONTEND": c["frontend_url"], "PROM": c["prometheus_url"], "LOKI": c["loki_url"], "JAEGER": c["jaeger_url"],
    "REQUEST_RATE_EXPR": s["request_rate"],
    "APP": binding.app, "SITE": binding.zone,
    "NEEDS_NETEM": int(bool(keys & {"service.slow_dependency", "service.lossy_dependency"})),
    "NEEDS_CHAOS": int(any(key.startswith("chaos.") for key in keys)),
    "NETEM_IMAGE": os.environ.get("MIRAGE_NETEM_IMAGE") or
                   ((os.environ.get("MIRAGE_REGISTRY", "").rstrip("/") + "/")
                    if os.environ.get("MIRAGE_REGISTRY", "").rstrip("/") else "") + "mirage/netem:alpine3.20-iproute2",
}.items():
    print(f"{k}={shlex.quote(str(v))}")
EOF
) || { echo "failed to read episode config: $CONFIG" >&2; exit 2; }
eval "$CONFIG_VALUES"
RELEASE=releases/$RELEASE_ID
LOCK=$LOG_DIR/$RUN_ID.lock
mkdir -p "$LOG_DIR" "$NULL_OUT"

log() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"; }
die() { log "STOP: $*"; exit 1; }

promq() {  # promq <expr> -> scalar or "none"
  curl -s --max-time 30 "$PROM/api/v1/query" --data-urlencode "query=$1" | python3 -c "import json,sys
try: d=json.load(sys.stdin)['data']['result']; print(d[0]['value'][1] if d else 'none')
except Exception: print('none')"
}
# Host-level rules (the pack's infrastructure.cluster group) describe this lab host, not the application: its kube-apiserver 5xx rate sits above the 5 % threshold most of the time (etcd on a slow disk), so KubeAPIServerErrorRateHigh fires for hours.
HOST_ALERTS='^(KubeAPIServerErrorRateHigh|NodeNotReady|NodeMemoryPressure|NodeDiskPressure|NodePIDPressure|CoreDNSServiceResolutionFailed|CoreDNSLatencyHigh)$'
firing() {  # firing alerts, host-level rules excluded
  curl -s --max-time 20 "$PROM/api/v1/alerts" | python3 -c "import json,sys,re
try: print(sum(1 for a in json.load(sys.stdin)['data']['alerts'] if a['state']=='firing' and not re.match(r'$HOST_ALERTS', a['labels'].get('alertname',''))))
except Exception: print(999)"
}
http_code() { curl -s -o /dev/null -w '%{http_code}' --max-time 15 "$1"; }
sealed() { python3 -c "import json,sys; sys.exit(0 if json.load(open('$1/manifest.json')).get('sealed') is True else 1)" 2>/dev/null; }
has_ref() { python3 -c "import json,sys; sys.exit(0 if '$SEED' in json.load(open('$RELEASE/refs.json')) else 1)" 2>/dev/null; }
is_astronomy() { [[ $NS == astronomy-shop-* ]]; }

# ---- the gate ----------------------------------------------------------------------------------
check() {  # check <label> <need> <got> [eq|ge]
  local label=$1 need=$2 got=$3 how=${4:-eq} pass=0
  case $how in
    eq) [ "$got" = "$need" ] && pass=1 ;;
    ge) python3 -c "import sys; sys.exit(0 if '$got' not in ('none','') and float('$got') >= $need else 1)" && pass=1 ;;
  esac
  [ $pass = 1 ] || OK=0
  printf '  %-4s %-40s %s (need %s%s)\n' "$([ $pass = 1 ] && echo ok || echo MISS)" "$label" "$got" "$([ $how = ge ] && echo '>= ')" "$need"
}

gate_status() {
  OK=1
  local v
  pgrep -f 'python[0-9.]* -m harness' >/dev/null && v=running || v=none; check "harness process" none "$v"
  # `wc -l` pads its count with leading spaces on BSD/macOS, and `check`'s eq arm is a string comparison, so the unpadded form is what makes this gate portable.
  check "fault-state files" 0 "$(ls "$STATE_DIR" 2>/dev/null | wc -l | tr -d ' ')"
  check "$NS deployments not fully available" 0 "$(kubectl get deploy -n "$NS" -o json | python3 -c "import json,sys; print(sum(1 for d in json.load(sys.stdin)['items'] if (d['status'].get('availableReplicas') or 0) != d['spec']['replicas']))")"
  check "$NS pods not Running" 0 "$(kubectl get pods -n "$NS" --no-headers | grep -v Completed | grep -vc Running)"
  check "observe-agent pods not Running" 0 "$(kubectl get pods -n observe-agent --no-headers | grep -v Completed | grep -vc Running)"
  check "prometheus ready" 200 "$(http_code "$PROM/-/ready")"
  check "loki answering" 200 "$(http_code "$LOKI/loki/api/v1/labels")"
  check "jaeger answering" 200 "$(http_code "$JAEGER/")"
  check "frontend GET /" 200 "$(http_code "$FRONTEND/")"
  if is_astronomy; then
    local site=${NS#astronomy-shop-} dr=$NS-dr
    check "$NS off-pin images" 0 "$(kubectl get deploy -n "$NS" -o json | python3 -c "import json,sys; print(sum(1 for d in json.load(sys.stdin)['items'] for c in d['spec']['template']['spec']['containers'] if 'mirage/demo' in c['image'] and '$PIN-' not in c['image']))")"
    check "$NS flagd flags on" 0 "$(kubectl get cm flagd-config -n "$NS" -o jsonpath='{.data.demo\.flagd\.json}' | python3 -c "import json,sys; print(sum(1 for k,x in json.load(sys.stdin)['flags'].items() if x.get('defaultVariant')!='off'))")"
    check "$NS services" 19 "$(kubectl get svc -n "$NS" --no-headers | grep -vc '^otel-collector')"
    check "$dr deployments at 1" 17 "$(kubectl get deploy -n "$dr" -o custom-columns=R:.spec.replicas --no-headers | grep -c '^1$')"
    check "$dr consumers at 0" 2 "$(kubectl get deploy accounting fraud-detection -n "$dr" -o custom-columns=R:.spec.replicas --no-headers | grep -c '^0$')"
    check "astronomy-state-$site pods not Running" 0 "$(kubectl get pods -n "astronomy-state-$site" --no-headers | grep -v Completed | grep -vc Running)"
    check "failover controllers replicas" 0 "$(kubectl get deploy site-failover-z-a site-failover-z-b -n mirage-routing -o custom-columns=R:.spec.replicas --no-headers | paste -sd+ | bc)"
    check "load-generator replicas" 1 "$(kubectl get deploy load-generator -n mirage-routing -o jsonpath='{.spec.replicas}')"
    check "z-$site served-by" active "$(curl -sI --max-time 10 "$FRONTEND/" | tr -d '\r' | awk -F': ' 'tolower($1)=="x-mirage-served-by"{print $2}')"
    local p codes=""
    for p in "products" "cart?sessionId=gate&currencyCode=USD" "recommendations?productIds=OLJCESPC7Z" "data?contextKeys=gate"; do
      codes="$codes$(http_code "$FRONTEND/api/$p") "
    done
    check "GET products/cart/recommendations/data" "200 200 200 200 " "$codes"
    check "$NS req/s (5m)" 0.3 "$(promq "sum(rate(app_frontend_requests_total{k8s_namespace_name=\"$NS\"}[5m]))")" ge
  fi
  check "firing alerts" 0 "$(firing)"
  check "config request_rate (offered-load baseline)" "$MEDIAN_MIN" "$(promq "$REQUEST_RATE_EXPR")" ge
  # check.py is the core app's two-zone preflight: sites, state domains, the router.
  if [ "$OK" = 1 ] && is_astronomy; then
    local pre_output pre
    pre_output=$(timeout 400 uv run python scripts/env/check.py 2>&1)
    local pre_rc=$?
    if [ "$pre_rc" != 0 ] && ! [[ "$pre_output" == *"BLOCKED:"* ]]; then
      check "scripts/env/check.py execution" 0 "$pre_rc"
    fi
    # check.py prints one "BLOCKED: a; b" line; every item but this host's CPU floor is real
    pre=$(printf '%s\n' "$pre_output" | awk -F'BLOCKED: ' '/^BLOCKED:/{print $2}' | tr ';' '\n' | sed 's/^ *//' | grep -v '^host floor' | paste -sd';')
    check "scripts/env/check.py blockers (host floor allowed)" "" "$pre"
  fi
  [ "$OK" = 1 ]
}

# The router's 8080 selector pins every Locust session to a site by cookie; a storm that downs the edge redispatches them all to the other site for good.
LAST_RESTART=0
unstarve() {
  is_astronomy || return 0
  local now; now=$(date +%s); [ $((now - LAST_RESTART)) -ge 1800 ] || return 0
  pgrep -f 'python[0-9.]* -m harness' >/dev/null && return 0
  local served rate; served=$(curl -sI --max-time 10 "$FRONTEND/" | tr -d '\r' | awk -F': ' 'tolower($1)=="x-mirage-served-by"{print $2}')
  rate=$(promq "sum(rate(app_frontend_requests_total{k8s_namespace_name=\"$NS\"}[5m]))")
  python3 -c "import sys; sys.exit(0 if '$served'=='active' and '$rate' not in ('none','') and float('$rate') < 0.3 else 1)" || return 0
  log "remedy: $NS is active but starved ($rate req/s); restarting load-generator for fresh sessions"
  kubectl rollout restart deployment/load-generator -n mirage-routing >/dev/null \
    && kubectl rollout status deployment/load-generator -n mirage-routing --timeout=180s >/dev/null
  LAST_RESTART=$(date +%s)
}

wait_for_gate() {
  local start streak=0; start=$(date +%s)
  while :; do
    log "gate check:"
    if gate_status; then
      streak=$((streak + 1))
      [ $streak -ge 2 ] && { log "gate open (held $streak checks)"; return 0; }
      log "gate passed once; confirming in ${POLL_S}s"
    else
      streak=0; unstarve
      if [ "${ACCOUNTING_RECOVERY_ENABLED:-0}" = 1 ]; then
        recover_accounting_context || return 1
      fi
    fi
    [ $(( $(date +%s) - start )) -lt "$GATE_TIMEOUT_S" ] || die "gate closed for $((GATE_TIMEOUT_S / 3600)) h; leaving the cluster as it is"
    sleep $POLL_S
  done
}

recover_accounting_context() {
  # Recovery only: one retry per owner site, after fresh duplicate-key evidence.
  local shop evidence
  for shop in astronomy-shop-a astronomy-shop-b; do
    [[ " ${ACCOUNTING_RECOVERY_RETRIED:-} " == *" $shop "* ]] && continue
    evidence=$(kubectl logs deployment/accounting -n "$shop" --since=2m --tail=500 2>&1) || return 1
    if printf '%s' "$evidence" | grep -Eq '23505|order_pkey'; then
      log "recovery: duplicate-key evidence in $shop accounting; restarting once"
      printf '%s\n' "$evidence"
      ACCOUNTING_RECOVERY_RETRIED="${ACCOUNTING_RECOVERY_RETRIED:-} $shop"
      kubectl rollout restart deployment/accounting -n "$shop" || return 1
      kubectl rollout status deployment/accounting -n "$shop" --timeout=180s || return 1
    fi
  done
}

restore_health() {
  log "recovery: waiting for harness close-out"
  if pgrep -f 'python[0-9.]* -m harness' >/dev/null; then
    log "STOP: harness still running; refusing concurrent recovery"
    return 1
  fi
  sleep 120
  local left
  left=$(python3 - "$STATE_DIR" <<'PYSTATE'
from pathlib import Path
import sys
p = Path(sys.argv[1])
print(len(list(p.iterdir())) if p.exists() else 0)
PYSTATE
  ) || return 1
  if [ "$left" != 0 ]; then
    log "STOP: $left fault-state files remain; preserve them for fault recovery; do not start another run"
    return 1
  fi
  if is_astronomy; then
    log "recovery: restoring both owner sites and warm standby replicas"
    kubectl scale deployment site-failover-z-a site-failover-z-b -n mirage-routing --replicas=0 || return 1
    # Cart's init container requires a writable Valkey before app rollout can finish.
    log "recovery: restoring Valkey leadership before app reset"
    uv run python - <<'PYVALKEY' || return 1
import sys
sys.path.insert(0, "envs/apps/astronomy-shop")

from failback import failback_valkey
from site_profile import load_inventory
from sregym.service.kubectl import KubeCtl

kubectl = KubeCtl()
for site in load_inventory().sites:
    failback_valkey(kubectl, site)
PYVALKEY
    # The harness reverts what it injected, not what the agent changed. An agent's rollout undo
    # lands on whatever revision the ReplicaSet history holds, which can be an earlier fault's, and
    # the site failback below waits for every Deployment to roll out. So redeploy at the pin and
    # drop the ReplicaSet history first.
    log "recovery: returning $NS to the pin and dropping ReplicaSet history"
    kubectl delete deployment --all -n "$NS" --wait=true --timeout=300s || return 1
    uv run python envs/apps/astronomy-shop/deploy.py --site "z-${NS#astronomy-shop-}" --role active || return 1
    kubectl get rs -n "$NS" -o json | python3 -c 'import json,sys
try: print("\n".join(r["metadata"]["name"] for r in json.load(sys.stdin)["items"] if not r["spec"].get("replicas")))
except Exception: pass' | xargs -r kubectl delete rs -n "$NS" || return 1
    local site
    for site in z-a z-b; do
      bash scripts/env/restore-zone.sh "$site" || return 1
    done
    # A site failback restarts that site's Kafka brokers, and the demo's two consumers do not rejoin
    # their group afterwards, so their lag grows until KafkaConsumerGroupLagHigh closes the gate.
    # Restart both consumers on both sites.
    log "recovery: restarting the Kafka consumers of both sites"
    local shop
    for shop in astronomy-shop-a astronomy-shop-b; do
      kubectl rollout restart deployment/accounting deployment/fraud-detection -n "$shop" || return 1
      kubectl rollout status deployment/accounting -n "$shop" --timeout=180s || return 1
      kubectl rollout status deployment/fraud-detection -n "$shop" --timeout=180s || return 1
    done
    kubectl scale deployment/load-generator -n mirage-routing --replicas=1 || return 1
    kubectl rollout restart deployment/load-generator -n mirage-routing || return 1
    kubectl rollout status deployment/load-generator -n mirage-routing --timeout=180s || return 1
    LAST_RESTART=$(date +%s)
  elif [ "$APP" = online-boutique ] || [ "$APP" = train-ticket ]; then
    # The harness reverts only what it injected.
    log "recovery: resetting $NS to the pin"
    kubectl delete deployment --all -n "$NS" --wait=true --timeout=300s || return 1
    if [ "$APP" = train-ticket ]; then
      # One table does not come back clean. ts-consign-price-service writes an index-0 price row each time it starts: its init code saves the row it read under a new id, and the table has no unique key on idx.
      log "recovery: emptying ts-consign-price-service's price table before the service starts"
      uv run python envs/apps/train-ticket/deploy.py --site "$SITE" --only mysql || return 1
      kubectl exec deployment/mysql -n "$NS" -- \
        sh -c 'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" "$MYSQL_DATABASE" -e "DELETE FROM consign_price"' || return 1
    fi
    # The deploy waits on every rollout, and an apiserver restart can drop that wait mid-wave, so a
    # failed deploy is run once more.
    if ! uv run python "envs/apps/$APP/deploy.py" --site "$SITE"; then
      log "recovery: the $NS deploy failed; running it once more"
      uv run python "envs/apps/$APP/deploy.py" --site "$SITE" || return 1
    fi
  fi
  log "recovery: verifying health and traffic baseline"
  if is_astronomy; then
    ACCOUNTING_RECOVERY_ENABLED=1
    ACCOUNTING_RECOVERY_RETRIED=""
  fi
  wait_for_gate || return 1
  ACCOUNTING_RECOVERY_ENABLED=0
  log "recovery: cluster healthy"
}

after_run() {  # after_run <bundle> <label> — sealed, faults reverted, one summary line
  local bundle=$1 label=$2
  sealed "$bundle" || die "$label: $bundle is not sealed"
  log "$label: sealed; ledger=$(wc -l < "$bundle/ledger.jsonl") injection_failed=$(grep -c injection_failed "$bundle/events.jsonl" 2>/dev/null || echo 0) llm_calls=$(wc -l < "$bundle/llm.jsonl")"

}

# ---- the runs ----------------------------------------------------------------------------------
recreate_cluster() {
  # Called under cluster-storm.lock, before any gate or episode mutation.
  [ "$(kubectl config current-context)" = kind-mirage ] || die "recreate requires current context kind-mirage"
  [ "${MARATHON_ENV:-kind}" = kind ] || die "recreate supports kind only"
  if pgrep -f 'python[0-9.]* -m harness' >/dev/null; then
    die "harness still running; refusing cluster deletion"
  fi
  local generation archive node_image app_selection
  local -a up_apps
  generation="$(date -u +%Y%m%dT%H%M%SZ)-$$"
  archive="$LOG_DIR/$RUN_ID.rebuild-$generation"
  mkdir -p "$archive" || return 1
  log "recreate: generation=$generation diagnostics=$archive"
  # A dirty old application is expected here; only host prerequisites may block deletion.
  uv run python scripts/env/check.py --host-only || return 1
  [ "$(realpath /dev/shm/mirage-etcd)" = /dev/shm/mirage-etcd ] || return 1
  if [ "$NEEDS_NETEM" = 1 ]; then
    # Load the resolved override/registry tag too: no dependence on a private
    # registry's pull credentials inside newly created nodes.
    if ! docker image inspect "$NETEM_IMAGE" >/dev/null 2>&1; then
      if [ "$NETEM_IMAGE" = mirage/netem:alpine3.20-iproute2 ]; then
        log "STOP: build mirage/netem:alpine3.20-iproute2 first (README step 2)"; return 1
      fi
      docker pull "$NETEM_IMAGE" || return 1
    fi
  fi
  # Keep failed-run diagnostics on the host before deleting any Kubernetes resources.
  kubectl get nodes -o json > "$archive/nodes-before.json" || return 1
  kubectl get pods,pvc -A -o wide > "$archive/resources-before.txt" || return 1
  # Telemetry creates empty application namespaces too, so namespace existence
  # (or a local image pin) does not prove an application was actually deployed.
  kubectl get deployments,statefulsets -A -o json > "$archive/workloads-before.json" || return 1
  app_selection=$(python3 - "$archive" "$APP" <<'PYAPPS'
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
workloads = json.loads((p/'workloads-before.json').read_text())['items']
namespaces = {item['metadata']['namespace'] for item in workloads}
profiles = {
    'as': ('astronomy-shop', {'astronomy-shop', 'astronomy-shop-a', 'astronomy-shop-a-dr',
                             'astronomy-shop-b', 'astronomy-shop-b-dr', 'astronomy-state-a', 'astronomy-state-b'}),
    'ob': ('online-boutique', {'online-boutique-a', 'online-boutique-b'}),
    'tt': ('train-ticket', {'train-ticket-a', 'train-ticket-b'}),
}
selected = [key for key, (_, scope) in profiles.items() if namespaces & scope]
if not workloads:
    # An empty kind cluster has no application to infer. Accept only base namespaces.
    import subprocess
    existing = {n['metadata']['name'] for n in json.loads(subprocess.check_output(
        ['kubectl', 'get', 'namespaces', '-o', 'json']))['items']}
    if existing <= {'default', 'kube-system', 'kube-public', 'kube-node-lease'}:
        selected = [key for key, (app, _) in profiles.items() if app == sys.argv[2]]
if not selected or sys.argv[2] not in {profiles[key][0] for key in selected}:
    raise SystemExit('cannot identify the current experiment application in the old cluster; refusing deletion')
for key in selected:
    pin = Path('envs/apps') / profiles[key][0] / 'image-pin.json'
    if not pin.is_file():
        raise SystemExit(f'missing image pin for deployed application: {pin}; refusing deletion')
(p/'applications.json').write_text(json.dumps({'up_apps': selected, 'workload_namespaces': sorted(namespaces)}, indent=2)+'\n')
print(' '.join(selected))
PYAPPS
  ) || return 1
  read -r -a up_apps <<< "$app_selection"
  [ "${#up_apps[@]}" -gt 0 ] || return 1
  log "recreate: restoring applications from old cluster: ${up_apps[*]}"
  node_image=$(docker inspect -f '{{.Config.Image}}' mirage-control-plane) || return 1
  [ -n "$node_image" ] || return 1
  bash scripts/env/port-forward.sh stop || return 1
  bash scripts/env/down.sh --yes || return 1
  # down.sh deletes the containers, but etcd is bind-mounted from the HOST tmpfs.
  # Never let kind reuse the old API objects, secrets, PVCs or consumer configuration.
  [ "$(realpath /dev/shm/mirage-etcd)" = /dev/shm/mirage-etcd ] || return 1
  if docker inspect mirage-control-plane >/dev/null 2>&1; then
    log "STOP: control-plane container survived deletion"; return 1
  fi
  docker run --rm --network none --entrypoint sh \
    --mount type=bind,src=/dev/shm/mirage-etcd,dst=/reset-etcd "$node_image" \
    -c 'find /reset-etcd -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +' || return 1
  # Fault closures belong to the deleted cluster. Archive rather than silently discard them.
  if [ -d "$STATE_DIR" ]; then
    cp -a "$STATE_DIR" "$archive/fault-state" || return 1
    rm -rf -- "$STATE_DIR" || return 1
  fi
  mkdir -p "$STATE_DIR" || return 1
  if [[ " ${up_apps[*]} " == *" as "* ]]; then
    MARATHON_ALERT_INFRASTRUCTURE=1 MARATHON_ALERT_APPLICATION=1 \
      bash scripts/env/up.sh "${up_apps[@]}" || return 1
  else
    # ob/tt do not have Astronomy's metric sources. Do not inherit its switches.
    (unset MARATHON_ALERT_INFRASTRUCTURE MARATHON_ALERT_APPLICATION
      bash scripts/env/up.sh "${up_apps[@]}") || return 1
  fi
  if [ "$NEEDS_NETEM" = 1 ]; then
    kind load docker-image "$NETEM_IMAGE" --name mirage || return 1
  fi
  if [ "$NEEDS_CHAOS" = 1 ]; then
    uv run python envs/chaos/deploy.py || return 1
  fi
  # The deployment profile starts automatic failover controllers; storms own
  # failover explicitly and the episode gate requires these controllers stopped.
  if is_astronomy; then
    kubectl scale deployment site-failover-z-a site-failover-z-b \
      -n mirage-routing --replicas=0 || return 1
  fi
  local layers=0 forward_status name
  is_astronomy && layers=1
  MARATHON_ALERT_INFRASTRUCTURE=$layers MARATHON_ALERT_APPLICATION=$layers \
    uv run python envs/telemetry/deploy.py || return 1
  # Background forwarding wrappers must not keep episode/cluster locks alive
  # after this scheduler exits, otherwise the next rebuild can never acquire them.
  bash scripts/env/port-forward.sh start 8>&- 9>&- || return 1
  forward_status=$(bash scripts/env/port-forward.sh status) || return 1
  printf '%s\n' "$forward_status"
  for name in frontend prometheus jaeger loki alertmanager; do
    printf '%s\n' "$forward_status" | grep -q "^$name: running" || return 1
  done
  # The gate now sees exactly the alert layers that the episode will use.
  kubectl get nodes -o json > "$archive/nodes-after.json" || return 1
  python3 - "$archive" <<'PYREBUILD' || return 1
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
old = {n['metadata']['uid'] for n in json.loads((p/'nodes-before.json').read_text())['items']}
new = {n['metadata']['uid'] for n in json.loads((p/'nodes-after.json').read_text())['items']}
if not new or old & new:
    raise SystemExit('cluster recreation did not replace all node identities')
(p/'complete.json').write_text(json.dumps({'recreated': True, 'node_uids': sorted(new)}, indent=2)+'\n')
PYREBUILD
  log "recreate: complete generation=$generation"
}

prepare_episode() {
  if [ "${RECREATE_CLUSTER:-0}" = 1 ]; then
    recreate_cluster || die "cluster recreation failed; no episode started"
  fi
  wait_for_gate || die "environment gate failed; no episode started"
}

finish_episode() {
  if [ "${RECREATE_CLUSTER:-0}" = 1 ]; then
    # Do not let a dirty old cluster block a completed bundle's scoring/reference.
    # The next executed episode destroys it. On failure retain it for diagnosis.
    if pgrep -f 'python[0-9.]* -m harness' >/dev/null; then
      die "harness still running after episode; refusing to continue"
    fi
    log "close-out: cluster retained for diagnostics; next episode will recreate it"
  else
    restore_health || die "cluster recovery failed; do not start another run"
  fi
}

run_null() {
  local bundle=$NULL_OUT/$RUN_ID-null
  if has_ref; then log "null: $RELEASE/refs.json already has seed $SEED; skipping"; return 0; fi
  if ! sealed "$bundle"; then
    prepare_episode
    rm -rf "$bundle" "$bundle.workspace"
    # The reference must see the alert layers its scored runs will see.
    local on=0
    is_astronomy && on=1
    log "null: deploying telemetry with alert layers $([ $on = 1 ] && echo all || echo none)"
    MARATHON_ALERT_INFRASTRUCTURE=$on MARATHON_ALERT_APPLICATION=$on uv run python envs/telemetry/deploy.py \
      > "$LOG_DIR/$RUN_ID-null.telemetry.log" 2>&1 \
      || die "null: telemetry deploy failed; see $LOG_DIR/$RUN_ID-null.telemetry.log"
    log "null: starting agentless run ($TICKS x ${TICK_S}s) -> $bundle"
    local run_rc=0
    uv run python -m harness --config "$CONFIG" --continuous --null --out "$NULL_OUT" > "$LOG_DIR/$RUN_ID-null.log" 2>&1 \
      || run_rc=$?
    finish_episode
    [ "$run_rc" = 0 ] || die "null: harness exited $run_rc; see $LOG_DIR/$RUN_ID-null.log"
    after_run "$bundle" null
  else
    log "null: $bundle is already sealed; rendering its reference"
  fi
  # Each application's problems live in its own library.
  local library=harness/configs/problems/library-as.yaml
  case $APP in
    online-boutique) library=harness/configs/problems/library-ob.yaml ;;
    train-ticket) library=harness/configs/problems/library-tt.yaml ;;
  esac
  local routes=()
  [ -f "$RELEASE/routes.json" ] && routes=(--routes "$RELEASE/routes.json")
  uv run python -m harness.render_release --config "$CONFIG" --release-dir "$RELEASE" --library "$library" \
    "${routes[@]}" --refs-from "$bundle" --force > "$LOG_DIR/$RUN_ID-null.render.log" 2>&1 \
    || die "null: render_release failed; see $LOG_DIR/$RUN_ID-null.render.log"
  has_ref || die "null: reference for seed $SEED not written"
  log "null: refs.json[$SEED] = $(python3 -c "import json; print(json.load(open('$RELEASE/refs.json'))['$SEED'])")"
}

run_scored() {
  local bundle=$SCORED_OUT/$RUN_ID metrics=$SCORED_OUT/$RUN_ID.metrics.json
  if [ -s "$metrics" ]; then log "scored: $metrics exists; skipping"; return 0; fi
  if sealed "$bundle"; then
    log "scored: $bundle is sealed and $metrics is missing; scoring the sealed bundle, not re-running it"
    uv run python -m scoring "$bundle" --out "$metrics" --release "$RELEASE" \
      || die "scored: scoring the sealed bundle failed"
    [ -s "$metrics" ] || die "scored: $metrics missing"
    log "scored: $metrics"
    return 0
  fi
  has_ref || log "scored: WARNING no reference for seed $SEED in $RELEASE/refs.json; the degradation ratio will be empty until re-scored"
  prepare_episode
  [ -d "$bundle" ] && { log "scored: removing the unscored bundle $bundle from an earlier attempt"; rm -rf "$bundle" "$bundle.workspace"; }
  # The trajectory is written beside the bundle in append mode and survives the bundle's removal; an earlier attempt's lines would otherwise sit in front of this run's.
  [ -f "$bundle.trajectory.jsonl" ] && mv "$bundle.trajectory.jsonl" "$LOG_DIR/$RUN_ID.trajectory.$(date -u +%Y%m%dT%H%M%SZ).jsonl"
  # Both alert layers read Astronomy-only sources, so they are on for the core app and off for any other application.
  local layers=none
  is_astronomy && layers=all
  # A route named in the shell wins; an unnamed one is left to the harness, which reads .env.
  local route=()
  [ -n "${MARATHON_PROVIDER:-}" ] && route+=(--provider "$MARATHON_PROVIDER")
  [ -n "${MARATHON_MODEL_ID:-}" ] && route+=(--model "$MARATHON_MODEL_ID")
  log "scored: starting run_e2e (telemetry with alert layers $layers, agent episode $TICKS x ${TICK_S}s, score; cap \$$MAX_USD)"
  local run_rc=0
  uv run python scripts/run_e2e.py --config "$CONFIG" --skip-up --skip-down --alert-layers "$layers" \
    "${route[@]}" \
    --max-usd "$MAX_USD" > "$LOG_DIR/$RUN_ID.scored.log" 2>&1 || run_rc=$?
  finish_episode
  [ "$run_rc" = 0 ] || die "scored: run_e2e exited $run_rc; see $LOG_DIR/$RUN_ID.scored.log"
  after_run "$bundle" scored
  [ -s "$metrics" ] || die "scored: $metrics missing"
  log "scored: $metrics"
}

# A cluster-scoped release starts as a copy of its base: the harness loads release.json, rules,
# aliases and routes before the run, and the null render rewrites them with --force. refs.json is
# never copied — the measured null of another cluster is exactly what the suffix keeps out.
prepare_cluster() {
  [ -n "$CLUSTER" ] || return 0
  local manifest base=releases/$CLUSTER_BASE_RELEASE_ID pin_repository
  # Nodes pull, so the pin must name the registry: deploy.py renders the chart from it, and a patch
  # fault names (and pushes) its rebuilt image after it. A bare `mirage/demo` pin would push to
  # docker.io and redeploy images no node can pull. Re-pin without rebuilding:
  #   uv run python envs/apps/<app>/build_images.py --skip-build --registry <registry>
  if [ -n "$CLUSTER_REGISTRY" ] && [ "$APP" != train-ticket ]; then
    pin_repository=$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['image_repository'])" \
      "envs/apps/$APP/image-pin.json") || die "cluster $CLUSTER_NAME: cannot read envs/apps/$APP/image-pin.json"
    [[ $pin_repository == "$CLUSTER_REGISTRY"/* ]] || die "cluster $CLUSTER_NAME: envs/apps/$APP/image-pin.json names $pin_repository, which the nodes cannot pull; re-pin it with build_images.py --skip-build --registry $CLUSTER_REGISTRY"
  fi
  for manifest in $CLUSTER_MANIFESTS; do
    kubectl apply -f "$manifest" >/dev/null || die "cluster $CLUSTER_NAME: kubectl apply -f $manifest failed"
  done
  if [ "$RELEASE" != "$base" ] && [ ! -f "$RELEASE/release.json" ]; then
    [ -f "$base/release.json" ] || die "cluster $CLUSTER_NAME: base release $base has no release.json"
    python3 - "$base" "$RELEASE" "$RELEASE_ID" <<'PYSEED' || die "cannot seed $RELEASE from $base"
import json, shutil, sys
from pathlib import Path
base, release, release_id = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
release.mkdir(parents=True, exist_ok=True)
for item in base.iterdir():
    if item.name == "refs.json" or (release / item.name).exists():
        continue
    (shutil.copytree if item.is_dir() else shutil.copy2)(item, release / item.name)
manifest = json.loads((base / "release.json").read_text())
manifest["release_id"] = release_id
(release / "release.json").write_text(json.dumps(manifest, indent=2) + "\n")
PYSEED
    log "cluster $CLUSTER_NAME: seeded $RELEASE from $base (no refs.json)"
  fi
}

# ---- main --------------------------------------------------------------------------------------
case $MODE in
  --check) gate_status; exit $? ;;
  auto|null|scored|--rebuild-only) ;;
  *) echo "mode must be auto, null, scored, --check or --rebuild-only" >&2; exit 2 ;;
esac
exec 8>"$LOG_DIR/cluster-storm.lock"; flock -n 8 || die "another storm run holds the cluster lock"
exec 9>"$LOCK"; flock -n 9 || die "another run-storm.sh holds $LOCK"
log "$RUN_ID (seed $SEED, release $RELEASE_ID, namespace $NS): mode $MODE${CLUSTER:+, cluster $CLUSTER}"
prepare_cluster
case $MODE in
  --rebuild-only) prepare_episode; log "rebuild-only: environment accepted; no episode started" ;;
  null)   run_null ;;
  scored) run_scored ;;
  auto)   has_ref || run_null; run_scored ;;
esac
log "done"
