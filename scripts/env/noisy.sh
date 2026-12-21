#!/usr/bin/env bash
# Restore the normal site-router HA probes, failover controllers, and Locust workload.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ROUTING_NS=mirage-routing

echo "==> redeploying site router + failover controllers from profile"
(
  cd "$ROOT/envs/apps/astronomy-shop"
  uv run python -c 'from deploy import deploy_router; from sregym.service.kubectl import KubeCtl; deploy_router(KubeCtl())'
)

echo "==> restarting site router to load the rendered ConfigMap"
kubectl -n "$ROUTING_NS" rollout restart deployment/mirage-site-router
kubectl -n "$ROUTING_NS" rollout status deployment/mirage-site-router --timeout=180s

echo "==> scaling load-generator to 1"
kubectl -n "$ROUTING_NS" scale deployment/load-generator --replicas=1
kubectl -n "$ROUTING_NS" rollout status deployment/load-generator --timeout=180s

cat <<EOF
noisy: load-generator=1, site-failover restored, router HTTP healthchecks restored
  optional check: uv run python $ROOT/scripts/env/check.py
EOF
