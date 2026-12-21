#!/usr/bin/env bash
set -euo pipefail

ORBIT_FIXTURE_NAMESPACE="${ORBIT_FIXTURE_NAMESPACE:-astronomy-shop}"
ORBIT_FIXTURE_DEPLOYMENT="${ORBIT_FIXTURE_DEPLOYMENT:-frontend}"
ORBIT_FIXTURE_CONTAINER="${ORBIT_FIXTURE_CONTAINER:-frontend}"
ORBIT_FIXTURE_ENV_NAME="PRODUCT_CATALOG_ADDR"
ORBIT_FIXTURE_GOOD_VALUE="${ORBIT_FIXTURE_GOOD_VALUE:-product-catalog:8080}"
ORBIT_FIXTURE_BAD_VALUE="${ORBIT_FIXTURE_BAD_VALUE:-product-catalog-orbit-invalid:8080}"
ORBIT_FIXTURE_PROMETHEUS_URL="${PROMETHEUS_BASE_URL:-http://127.0.0.1:9090}"
ORBIT_FIXTURE_TIMEOUT_SECONDS="${ORBIT_FIXTURE_TIMEOUT_SECONDS:-240}"

error_ratio_query='sum(rate(app_frontend_requests_total{k8s_namespace_name="astronomy-shop",status=~"5.."}[2m])) / clamp_min(sum(rate(app_frontend_requests_total{k8s_namespace_name="astronomy-shop"}[2m])), 0.001)'

usage() {
  echo "Usage: $0 {preflight|inject|status|wait-alert|reset|wait-clean}"
}

deployment_jsonpath() {
  local expression="$1"
  kubectl -n "$ORBIT_FIXTURE_NAMESPACE" get deployment "$ORBIT_FIXTURE_DEPLOYMENT" \
    -o "jsonpath=${expression}"
}

current_revision() {
  deployment_jsonpath '{.metadata.annotations.deployment\.kubernetes\.io/revision}'
}

current_value() {
  deployment_jsonpath "{.spec.template.spec.containers[?(@.name=='${ORBIT_FIXTURE_CONTAINER}')].env[?(@.name=='${ORBIT_FIXTURE_ENV_NAME}')].value}"
}

ready_replicas() {
  deployment_jsonpath '{.status.readyReplicas}'
}

desired_replicas() {
  deployment_jsonpath '{.spec.replicas}'
}

metric_value() {
  curl --max-time 10 -fsSG "${ORBIT_FIXTURE_PROMETHEUS_URL}/api/v1/query" \
    --data-urlencode "query=${error_ratio_query}" |
    python3 -c 'import json, sys
data = json.load(sys.stdin)
result = data.get("data", {}).get("result", [])
print(result[0]["value"][1] if result else "0")'
}

firing_alert_count() {
  curl --max-time 10 -fsS "${ORBIT_FIXTURE_PROMETHEUS_URL}/api/v1/alerts" |
    python3 -c 'import json, sys
alerts = json.load(sys.stdin).get("data", {}).get("alerts", [])
print(sum(
    alert.get("state") == "firing"
    and alert.get("labels", {}).get("alertname") == "HighRequestErrorRate"
    for alert in alerts
))'
}

preflight() {
  kubectl cluster-info >/dev/null
  curl --max-time 10 -fsS "${ORBIT_FIXTURE_PROMETHEUS_URL}/-/ready" >/dev/null

  local desired ready value alerts
  desired="$(desired_replicas)"
  ready="$(ready_replicas)"
  value="$(current_value)"
  alerts="$(firing_alert_count)"

  if [[ "$ready" != "$desired" ]]; then
    echo "preflight failed: ${ORBIT_FIXTURE_DEPLOYMENT} has ${ready:-0}/${desired} ready replicas" >&2
    return 1
  fi
  if [[ "$value" != "$ORBIT_FIXTURE_GOOD_VALUE" ]]; then
    echo "preflight failed: ${ORBIT_FIXTURE_ENV_NAME} is ${value@Q}, expected ${ORBIT_FIXTURE_GOOD_VALUE@Q}" >&2
    return 1
  fi
  if [[ "$alerts" != "0" ]]; then
    echo "preflight failed: HighRequestErrorRate is already firing" >&2
    return 1
  fi

  echo "preflight ok: revision=$(current_revision) replicas=${ready}/${desired} error_ratio=$(metric_value)"
}

inject() {
  preflight
  local before after
  before="$(current_revision)"
  kubectl -n "$ORBIT_FIXTURE_NAMESPACE" set env \
    "deployment/${ORBIT_FIXTURE_DEPLOYMENT}" \
    "${ORBIT_FIXTURE_ENV_NAME}=${ORBIT_FIXTURE_BAD_VALUE}"
  kubectl -n "$ORBIT_FIXTURE_NAMESPACE" rollout status \
    "deployment/${ORBIT_FIXTURE_DEPLOYMENT}" \
    --timeout="${ORBIT_FIXTURE_TIMEOUT_SECONDS}s"
  after="$(current_revision)"
  if [[ "$after" == "$before" ]]; then
    echo "inject failed: deployment revision did not change" >&2
    return 1
  fi
  echo "fault injected: revision=${before}->${after} ${ORBIT_FIXTURE_ENV_NAME}=${ORBIT_FIXTURE_BAD_VALUE}"
}

status() {
  echo "revision=$(current_revision)"
  echo "${ORBIT_FIXTURE_ENV_NAME}=$(current_value)"
  echo "replicas=$(ready_replicas)/$(desired_replicas)"
  echo "error_ratio=$(metric_value)"
  echo "firing_HighRequestErrorRate=$(firing_alert_count)"
}

wait_for_state() {
  local expected="$1"
  local deadline=$((SECONDS + ORBIT_FIXTURE_TIMEOUT_SECONDS))
  while ((SECONDS < deadline)); do
    local alerts ratio
    alerts="$(firing_alert_count)"
    ratio="$(metric_value)"
    echo "error_ratio=${ratio} firing_HighRequestErrorRate=${alerts}"
    if [[ "$expected" == "alert" && "$alerts" != "0" ]]; then
      return 0
    fi
    if [[ "$expected" == "clean" && "$alerts" == "0" ]] &&
      python3 -c 'import sys; raise SystemExit(0 if float(sys.argv[1]) < 0.01 else 1)' "$ratio"; then
      return 0
    fi
    sleep 10
  done
  echo "timed out waiting for ${expected} state" >&2
  return 1
}

reset() {
  local value
  value="$(current_value)"
  if [[ "$value" == "$ORBIT_FIXTURE_GOOD_VALUE" ]]; then
    echo "reset skipped: deployment is already on the healthy configuration"
    return 0
  fi
  kubectl -n "$ORBIT_FIXTURE_NAMESPACE" rollout undo "deployment/${ORBIT_FIXTURE_DEPLOYMENT}"
  kubectl -n "$ORBIT_FIXTURE_NAMESPACE" rollout status \
    "deployment/${ORBIT_FIXTURE_DEPLOYMENT}" \
    --timeout="${ORBIT_FIXTURE_TIMEOUT_SECONDS}s"
  value="$(current_value)"
  if [[ "$value" != "$ORBIT_FIXTURE_GOOD_VALUE" ]]; then
    echo "reset failed: ${ORBIT_FIXTURE_ENV_NAME} is ${value@Q}" >&2
    return 1
  fi
  echo "reset complete: revision=$(current_revision) ${ORBIT_FIXTURE_ENV_NAME}=${value}"
}

case "${1:-}" in
  preflight)
    preflight
    ;;
  inject)
    inject
    ;;
  status)
    status
    ;;
  wait-alert)
    wait_for_state alert
    ;;
  reset)
    reset
    ;;
  wait-clean)
    wait_for_state clean
    ;;
  *)
    usage >&2
    exit 2
    ;;
esac
