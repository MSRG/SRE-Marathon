#!/usr/bin/env bash
# Bring up the MIRAGE two-zone kind cluster. Incremental by design: runs everything that has
# landed (cluster, CNI, latency) and names what hasn't yet (deploys land with their envs/
# units). Non-destructive; safe to re-run. Preflight: scripts/env/check.py.
#
# Usage: up.sh [APP...], APP one of as, ob, tt.
# With no APP, every application that has an image pin is loaded and deployed. Naming APPs loads
# and deploys only those, so one application's I/O-heavy image load need not wait on the others';
# a named APP without a pin is refused before anything is created.
set -euo pipefail

CLUSTER="mirage"
CALICO_VERSION="v3.32.0" # Tested against the kind node's Kubernetes 1.36 release.
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

# 0/false/no is an explicit off. Unset is not off: Astronomy Shop then defaults both layers on.
alert_layer_off() {
  local lowered
  lowered="$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]')"
  [[ "$lowered" == "0" || "$lowered" == "false" || "$lowered" == "no" ]]
}

# CLI names are as|ob|tt. The directories under envs/apps/ keep their full names.
app_home() {
  case "$1" in
    as) printf '%s\n' "$ROOT/envs/apps/astronomy-shop" ;;
    online-boutique) printf '%s\n' "$ROOT/envs/apps/online-boutique" ;;
    train-ticket) printf '%s\n' "$ROOT/envs/apps/train-ticket" ;;
  esac
}

APPS=()
CHECK_APPS=()
for arg in "$@"; do
  case "$arg" in
    as) app="as" ;;
    online-boutique | ob) app="online-boutique" ;;
    train-ticket | tt) app="train-ticket" ;;
    *)
      echo "usage: up.sh [as|ob|tt ...] — unknown application '$arg'" >&2
      exit 2
      ;;
  esac
  home="$(app_home "$app")"
  if [[ ! -f "$home/image-pin.json" ]]; then
    echo "up: $app has no image pin ($home/image-pin.json) — build or pull its images first" >&2
    exit 1
  fi
  APPS+=("$app")
done

# Whether to load and deploy APP: the ones named, or with none named, every pinned one.
wants() {
  if [[ ${#APPS[@]} -eq 0 ]]; then
    [[ -f "$(app_home "$1")/image-pin.json" ]]
  else
    [[ " ${APPS[*]} " == *" $1 "* ]]
  fi
}

if ! kind get clusters 2>/dev/null | grep -qx "$CLUSTER"; then
  echo "==> creating kind cluster '$CLUSTER' (two zones; etcd on /dev/shm, see envs/clusters/kind/README.md)"
  mkdir -p /dev/shm/mirage-etcd
  kind create cluster --config "$ROOT/envs/clusters/kind/cluster.yaml"
else
  echo "==> cluster '$CLUSTER' already exists"
fi

# kind names the context kind-<cluster>. Bind it before any kubectl that can change a cluster.
# use-context only rewrites the kubeconfig current-context; a missing context exits here, so a
# shell pointed at another cluster is not patched.
KUBE_CONTEXT="kind-${CLUSTER}"
if ! kubectl config get-contexts -o name 2>/dev/null | grep -qx "$KUBE_CONTEXT"; then
  echo "up: kubectl has no context ${KUBE_CONTEXT}; current is '$(kubectl config current-context 2>/dev/null || echo none)'. No cluster changes written." >&2
  exit 1
fi
kubectl config use-context "$KUBE_CONTEXT" >/dev/null
current_context="$(kubectl config current-context 2>/dev/null || true)"
if [[ "$current_context" != "$KUBE_CONTEXT" ]]; then
  echo "up: context is '${current_context}', expected ${KUBE_CONTEXT}. No cluster changes written." >&2
  exit 1
fi
echo "==> kubectl context ${KUBE_CONTEXT}"

if [[ "$(uname)" == "Darwin" ]]; then
  echo "==> raising inotify limits inside the Docker Desktop VM"
  docker run --privileged --pid=host --rm alpine nsenter -t 1 -m -u -n -i \
    sh -c 'sysctl -w fs.inotify.max_user_instances=1024 fs.inotify.max_user_watches=1048576' >/dev/null
fi

# A Calico already at the pinned version and rolled out is reused, so a re-run does not restart the
# CNI under a running application.
calico_image="$(kubectl -n kube-system get daemonset calico-node \
  -o jsonpath='{.spec.template.spec.containers[0].image}' 2>/dev/null || true)"
if [[ "$calico_image" == *":${CALICO_VERSION}" ]] \
  && kubectl -n kube-system rollout status daemonset/calico-node --timeout=10s >/dev/null 2>&1; then
  echo "==> Calico ${CALICO_VERSION} already installed and ready"
else
  echo "==> installing Calico ${CALICO_VERSION}"
  kubectl apply -f "https://raw.githubusercontent.com/projectcalico/calico/${CALICO_VERSION}/manifests/calico.yaml" >/dev/null
fi
# Docker Desktop suspend can leave Calico's host-side CNI token stale even when its Pods stay Ready.
if [[ "$(uname)" == "Darwin" ]]; then
  kubectl -n kube-system rollout restart daemonset/calico-node >/dev/null
  kubectl -n kube-system rollout restart deployment/calico-kube-controllers >/dev/null
fi
kubectl -n kube-system rollout status daemonset/calico-node --timeout=300s
kubectl -n kube-system rollout status deployment/calico-kube-controllers --timeout=300s

echo "==> waiting for nodes Ready"
kubectl wait --for=condition=Ready nodes --all --timeout=300s >/dev/null

echo "==> pinning cluster DNS to the neutral control plane"
kubectl patch deployment coredns -n kube-system --type=strategic \
  --patch-file "$ROOT/envs/clusters/kind/coredns-neutral-patch.yaml" >/dev/null
kubectl rollout status deployment/coredns -n kube-system --timeout=300s

echo "==> recording version pins"
{
  echo "# Written by scripts/env/up.sh — the concrete per-host pin (envs/clusters/kind/README.md)."
  echo "date: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "kind: $(kind version)"
  echo "node_image: $(docker inspect -f '{{.Config.Image}}' "${CLUSTER}-control-plane")"
  echo "calico: ${CALICO_VERSION}"
} > "$ROOT/envs/clusters/kind/VERSIONS.md"

echo "==> applying inter-zone latency"
bash "$ROOT/scripts/env/interzone_latency.sh"

# The base stack only: its opt-in rule layers (MARATHON_ALERT_INFRASTRUCTURE, MARATHON_ALERT_APPLICATION)
# preflight against the app's own metrics, so they go on after the app below.
echo "==> deploying agent telemetry (base stack)"
env MARATHON_ALERT_INFRASTRUCTURE=0 MARATHON_ALERT_APPLICATION=0 uv run python "$ROOT/envs/telemetry/deploy.py"

# Astronomy Shop runs fork-built images (envs/apps/astronomy-shop/CHART_PIN.md); building them is a
# separate, slower step, but kind drops every loaded image when a cluster is recreated, so re-load them here.
if wants as; then
  CHECK_APPS+=(--app as)
  echo "==> loading pinned as images into kind"
  uv run python "$ROOT/envs/apps/astronomy-shop/build_images.py" --load-only
  echo "==> deploying strict site-local app, state, router, and workload profile"
  uv run python "$ROOT/envs/apps/astronomy-shop/deploy.py"
  if ! alert_layer_off "${MARATHON_ALERT_INFRASTRUCTURE-}" || ! alert_layer_off "${MARATHON_ALERT_APPLICATION-}"; then
    echo "==> astronomy alert layers (unset means on; 0 turns a layer off)"
    uv run python "$ROOT/envs/telemetry/deploy.py" as
  fi
elif [[ ${#APPS[@]} -eq 0 ]]; then
  echo "==> as SKIPPED — no image pin yet; build it with:"
  echo "    uv run python envs/apps/astronomy-shop/build_images.py"
fi

# Online Boutique (envs/apps/online-boutique/CHART_PIN.md) is optional: deployed only once its images
# are pinned, the same way Astronomy Shop is.
if wants online-boutique; then
  CHECK_APPS+=(--app ob)
  echo "==> loading pinned Online Boutique images into kind"
  uv run python "$ROOT/envs/apps/online-boutique/build_images.py" --load-only
  echo "==> deploying Online Boutique (single site)"
  uv run python "$ROOT/envs/apps/online-boutique/deploy.py"
fi

# Train Ticket (envs/apps/train-ticket/UPSTREAM_PIN.md) is optional too and runs upstream's images:
# pinned by digest, loaded by tag, deployed in waves.
if wants train-ticket; then
  CHECK_APPS+=(--app tt)
  echo "==> loading pinned Train Ticket images into kind"
  uv run python "$ROOT/envs/apps/train-ticket/pin_images.py" --load-only
  echo "==> deploying Train Ticket (single site, staged)"
  uv run python "$ROOT/envs/apps/train-ticket/deploy.py"
fi

# Temporary: fault-control / Chaos Mesh stays out of this bring-up until the injection commit.
echo "==> skipping fault-control plane (envs/chaos — stage with failure-injection commit)"

echo "==> validating lifecycle state and headroom"
uv run python "$ROOT/scripts/env/check.py" "${CHECK_APPS[@]}"
echo "up: cluster ready — $(kubectl get nodes --no-headers | wc -l | tr -d ' ') nodes, zones labeled"
