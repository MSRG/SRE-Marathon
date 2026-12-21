#!/usr/bin/env bash
# One episode, twice: the agentless reference, then one agent run.
#
#   bash harness/schedules/sample_run.sh harness/configs/eval/single-injection-sample.yaml
#   bash harness/schedules/sample_run.sh harness/configs/eval/single-injection-sample.yaml --agent react
#
# The storm runner waits until the config's request_rate expression (an hour-long median on the
# full-storm template) holds, and gives up only after GATE_TIMEOUT_S, because the next experiment
# in a series shares the cluster and must find it already healthy. One experiment does not.
# Before the null run and again before the agent run, each target Deployment is returned to one
# replica and restarted, which puts a fresh pod in place of waiting for that window to age out.
#
# The agent is the one in the episode file. --agent runbook|react|rag|orbit replaces it with that
# in-repo baseline and runs it on the host with uv. An image cell sets agent.image in the file;
# --agent rewrites the command to `uv run`, which those images do not carry.
# The source YAML is never rewritten. Stop with SIGTERM to this script — never Ctrl-C the harness
# twice, its close-out is what reverts the fault.

set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT" || exit 1

usage() {
  echo "usage: sample_run.sh <episode.yaml> [--agent runbook|react|rag|orbit]"
}
if [ "${1:-}" = --help ] || [ "${1:-}" = -h ]; then usage; exit 0; fi
[ $# -gt 0 ] || { usage >&2; exit 2; }
CONFIG=$1
shift
AGENT=""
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
    --help|-h) usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done
[ -f "$CONFIG" ] || { echo "no such config: $CONFIG" >&2; exit 2; }

TEMP_CONFIG=""
STARTED=0
if [ -n "$AGENT" ]; then
  TEMP_CONFIG=$(mktemp "$ROOT/episode-once-XXXXXX.yaml") || exit 1
  python3 - "$CONFIG" "$TEMP_CONFIG" "$AGENT" <<'PYCONFIG' || exit 2
import sys
from pathlib import Path
import yaml
source, destination, agent_id = sys.argv[1:]
config = yaml.safe_load(Path(source).read_text())
modules = {"runbook": "runbook", "react": "react", "rag": "rag", "orbit": "orbit"}
config["agent_id"] = agent_id
suffix = "-" + agent_id
if not config["run_id"].endswith(suffix):
    config["run_id"] += suffix
agent = config.setdefault("agent", {})
agent["command"] = ["uv", "run", "python", "-m", "baselines." + modules[agent_id]]
agent.pop("image", None)
Path(destination).write_text(yaml.safe_dump(config, sort_keys=False))
PYCONFIG
  CONFIG=$TEMP_CONFIG
fi

LOG_DIR=runs/logs
NULL_OUT=runs/null
SCORED_OUT=runs
mkdir -p "$LOG_DIR" "$NULL_OUT"

eval "$(python3 - "$CONFIG" <<'EOF'
import sys, yaml, shlex
from faults.app_inventory import inventory
c = yaml.safe_load(open(sys.argv[1]))
binding = inventory(c["namespace"])
entries = c["problems"] if "problems" in c else [c["problem"]]
targets = []
for entry in entries:
    for name in entry.get("targets") or []:
        if name not in targets:
            targets.append(str(name))
if not targets:
    raise SystemExit("episode names no target service to restart")
for k, v in {
    "RUN_ID": c["run_id"], "SEED": c["seed"], "RELEASE_ID": c["release_id"], "NS": c["namespace"],
    "TICKS": c["ticks"], "TICK_S": c["tick_interval_s"],
    "APP": binding.app, "TARGETS": " ".join(targets),
}.items():
    print(f"{k}={shlex.quote(str(v))}")
EOF
)" || { echo "could not read $CONFIG" >&2; exit 1; }
RELEASE=releases/$RELEASE_ID

log() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"; }
die() { log "STOP: $*"; exit 1; }

cleanup() {
  local status=$?
  trap - EXIT
  [ -z "$TEMP_CONFIG" ] || rm -f -- "$TEMP_CONFIG"
  if [ "$status" != 0 ] && [ "$STARTED" = 1 ]; then
    log "run failed; restarting target services so a leftover fault is not left in place"
    restart_services || log "restart after failure did not finish"
  fi
  exit "$status"
}
trap cleanup EXIT

exec 8>"$LOG_DIR/cluster-storm.lock"
flock -n 8 || die "another run holds the cluster lock"

restart_services() {
  local name replicas
  for name in $TARGETS; do
    replicas=$(kubectl get deploy "$name" -n "$NS" -o jsonpath='{.spec.replicas}') \
      || die "no deployment $name in $NS"
    if [ "$replicas" != 1 ]; then
      log "$NS/$name has $replicas replicas; scaling to 1"
      kubectl scale deployment "$name" -n "$NS" --replicas=1 || die "could not scale $name"
    else
      log "restarting $NS/$name"
      kubectl rollout restart deployment "$name" -n "$NS" || die "could not restart $name"
    fi
    kubectl rollout status deployment "$name" -n "$NS" --timeout=180s \
      || die "restart of $name did not finish within 180s"
  done
}

log "$RUN_ID (seed $SEED, release $RELEASE_ID, namespace $NS): one null run, then one agent run"
log "port-forwards"
bash scripts/env/port-forward.sh start 8>&- 9>&- || die "port-forward failed"

# Both runs have to see the rule pack the release was rendered with.
if [[ $NS == astronomy-shop-* ]]; then
  log "telemetry: alert layers on"
  env MARATHON_ALERT_INFRASTRUCTURE=1 MARATHON_ALERT_APPLICATION=1 \
    uv run python envs/telemetry/deploy.py || die "telemetry deploy failed"
else
  log "telemetry: alert layers off"
  env MARATHON_ALERT_INFRASTRUCTURE=0 MARATHON_ALERT_APPLICATION=0 \
    uv run python envs/telemetry/deploy.py || die "telemetry deploy failed"
fi

log "null: restarting target services ($TARGETS)"
STARTED=1
restart_services
NULL_BUNDLE=$NULL_OUT/$RUN_ID-null
log "null: starting agentless run ($TICKS x ${TICK_S}s) -> $NULL_BUNDLE"
uv run python -m harness --config "$CONFIG" --continuous --null --release "$RELEASE" --out "$NULL_OUT" \
  || die "null run failed"
[ -d "$NULL_BUNDLE" ] || die "null bundle $NULL_BUNDLE was not written"

library=harness/configs/problems/library-as.yaml
case $APP in
  online-boutique) library=harness/configs/problems/library-ob.yaml ;;
  train-ticket) library=harness/configs/problems/library-tt.yaml ;;
esac
routes=()
[ -f "$RELEASE/routes.json" ] && routes=(--routes "$RELEASE/routes.json")
log "null: writing the reference into $RELEASE"
uv run python -m harness.render_release --config "$CONFIG" --release-dir "$RELEASE" --library "$library" \
  "${routes[@]}" --refs-from "$NULL_BUNDLE" --force \
  || die "could not write the null reference"

log "agent: restarting target services ($TARGETS)"
restart_services
AGENT_BUNDLE=$SCORED_OUT/$RUN_ID
log "agent: starting run ($TICKS x ${TICK_S}s) -> $AGENT_BUNDLE"
uv run python -m harness --config "$CONFIG" --continuous --release "$RELEASE" --out "$SCORED_OUT" \
  || die "agent run failed"
[ -d "$AGENT_BUNDLE" ] || die "agent bundle $AGENT_BUNDLE was not written"

log "scoring -> $AGENT_BUNDLE.metrics.json"
uv run python -m scoring "$AGENT_BUNDLE" --out "$AGENT_BUNDLE.metrics.json" --release "$RELEASE" \
  || die "scoring failed"

log "done: $NULL_BUNDLE and $AGENT_BUNDLE.metrics.json"
log "restarting target services so the cluster is left on a fresh pod"
restart_services
