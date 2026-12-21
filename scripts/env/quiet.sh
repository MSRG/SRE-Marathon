#!/usr/bin/env bash
# Quiet observation mode: no Locust workload and no HA HTTP probes that spam Jaeger.
# Routing ports 8081/8082 stay up and pin to each site's active stack.
# Restore with: scripts/env/noisy.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ROUTING_NS=mirage-routing

echo "==> scaling load-generator to 0"
kubectl -n "$ROUTING_NS" scale deployment/load-generator --replicas=0

echo "==> scaling site-failover controllers to 0"
kubectl -n "$ROUTING_NS" scale deployment/site-failover-z-a deployment/site-failover-z-b --replicas=0

echo "==> installing probe-free site router config"
kubectl -n "$ROUTING_NS" create configmap mirage-site-router --dry-run=client -o yaml \
  --from-file=haproxy.cfg=<(
    cat <<'EOF'
global
  maxconn 512
defaults
  mode http
  timeout connect 2s
  timeout client 30s
  timeout server 30s
frontend selector
  bind :8080
  acl wants_z_a req.hdr(X-MIRAGE-SITE) -i z-a
  use_backend z_a if wants_z_a
  acl wants_z_b req.hdr(X-MIRAGE-SITE) -i z-b
  use_backend z_b if wants_z_b
  default_backend default_sites
frontend listener_z_a
  bind :8081
  http-request set-header X-MIRAGE-SITE z-a
  default_backend z_a
frontend listener_z_b
  bind :8082
  http-request set-header X-MIRAGE-SITE z-b
  default_backend z_b
backend default_sites
  balance roundrobin
  cookie MIRAGE_SITE insert indirect nocache
  server z-a frontend-proxy.astronomy-shop-a.svc.cluster.local:8080 cookie za
  server z-b frontend-proxy.astronomy-shop-b.svc.cluster.local:8080 cookie zb
backend z_a
  http-response set-header X-MIRAGE-REQUESTED-SITE z-a
  http-response set-header X-MIRAGE-SERVED-BY active
  server active frontend-proxy.astronomy-shop-a.svc.cluster.local:8080
backend z_b
  http-response set-header X-MIRAGE-REQUESTED-SITE z-b
  http-response set-header X-MIRAGE-SERVED-BY active
  server active frontend-proxy.astronomy-shop-b.svc.cluster.local:8080
EOF
  ) | kubectl apply -f -

kubectl -n "$ROUTING_NS" patch deployment mirage-site-router --type=json -p='[
  {"op":"replace","path":"/spec/template/spec/containers/0/readinessProbe","value":{"tcpSocket":{"port":8081},"periodSeconds":10}}
]' >/dev/null
kubectl -n "$ROUTING_NS" rollout restart deployment/mirage-site-router
kubectl -n "$ROUTING_NS" rollout status deployment/mirage-site-router --timeout=180s

cat <<EOF
quiet: load-generator=0, site-failover=0, router HTTP healthchecks off
  hit z-a: http://localhost:8081/
  hit z-b: http://localhost:8082/
  restore: bash $ROOT/scripts/env/noisy.sh
EOF
