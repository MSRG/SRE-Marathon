#!/usr/bin/env bash
# Apply the two-zone netem latency plan to the mirage kind cluster's worker nodes.
# Topology physics, applied once at cluster-up (scripts/env/up.sh); idempotent via
# `tc qdisc replace`. Plan computation lives in envs/clusters/kind/topology.py (unit-tested);
# this script only harvests container IPs and execs the plan.
set -euo pipefail

CLUSTER="${CLUSTER:-mirage}"

pairs=()
for node in $(docker ps --format '{{.Names}}' | grep "^${CLUSTER}-worker"); do
  ip=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$node")
  [[ -n "$ip" ]] && pairs+=("${node}=${ip}")
done

if [[ ${#pairs[@]} -eq 0 ]]; then
  echo "interzone_latency: no ${CLUSTER}-worker containers found — is the cluster up?" >&2
  exit 1
fi

applied=0
while IFS=$'\t' read -r node cmd; do
  docker exec "$node" $cmd
  applied=$((applied + 1))
done < <(python3 envs/clusters/kind/topology.py "${pairs[@]}")

echo "interzone_latency: applied ${applied} tc commands across ${#pairs[@]} workers"
