#!/usr/bin/env bash
# Bring the MIRAGE stack up on an existing kubeadm cluster — the persistent-cluster twin of up.sh.
#
# The difference from up.sh is what it does NOT do. The cluster, its CNI, its StorageClass and its
# zone labels are provisioned once and outlive every run, so nothing here creates or destroys a
# node: this script deploys workloads onto a cluster that is already there. Images are pulled from
# a registry rather than copied in with `kind load`, because these nodes are machines this host
# cannot reach into.
#
# Non-destructive; safe to re-run. Preflight: MARATHON_ENV=kubeadm scripts/env/check.py.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
: "${MIRAGE_REGISTRY:?Set MIRAGE_REGISTRY to a registry reachable by the cluster}"
: "${MIRAGE_KUBE_CONTEXT:?Set MIRAGE_KUBE_CONTEXT to the intended kubectl context}"
export MIRAGE_REGISTRY
REGISTRY="$MIRAGE_REGISTRY"
EXPECTED_CONTEXT="$MIRAGE_KUBE_CONTEXT"

# A wrong context here deploys a two-zone benchmark into somebody else's cluster, so it is checked
# before anything is applied rather than discovered afterwards.
context="$(kubectl config current-context)"
if [[ "$context" != "$EXPECTED_CONTEXT" ]]; then
  echo "up-remote: refusing to run — kubectl context is '$context', expected '$EXPECTED_CONTEXT'." >&2
  echo "         export KUBECONFIG=<path>/cluster.conf, or set MIRAGE_KUBE_CONTEXT." >&2
  exit 1
fi

echo "==> cluster: $context ($(kubectl get nodes --no-headers | wc -l | tr -d ' ') nodes)"

echo "==> pinning cluster DNS to the neutral control planes"
kubectl patch deployment coredns -n kube-system --type=strategic \
  --patch-file "$ROOT/envs/clusters/kind/coredns-neutral-patch.yaml" >/dev/null
kubectl rollout status deployment/coredns -n kube-system --timeout=300s

echo "==> deploying agent telemetry"
uv run python "$ROOT/envs/telemetry/deploy.py"

if [[ -f "$ROOT/envs/apps/astronomy-shop/image-pin.json" ]]; then
  echo "==> deploying strict site-local app, state, router, and workload profile"
  uv run python "$ROOT/envs/apps/astronomy-shop/deploy.py"
else
  echo "==> core app SKIPPED — no image pin yet. Build on an amd64 host that can reach the"
  echo "    registry, then re-run this script:"
  echo "    python3 envs/apps/astronomy-shop/build_images.py --fork <fork> --registry $REGISTRY"
fi

echo "==> applying inter-zone latency"
uv run python "$ROOT/scripts/env/interzone_latency_remote.py"

echo "==> validating lifecycle state and headroom"
MARATHON_ENV=kubeadm uv run python "$ROOT/scripts/env/check.py"
echo "up-remote: stack ready on $context"
