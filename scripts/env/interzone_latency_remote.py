#!/usr/bin/env python3
"""Apply the two-zone netem latency plan to a kubeadm cluster's worker nodes.

The kind twin of this script (`interzone_latency.sh`) reaches into node containers with
`docker exec`, which has no meaning when the nodes are machines this host does not own. Here the
plan is carried by a DaemonSet instead: each pod runs in its node's own network namespace
(`hostNetwork`) with `NET_ADMIN`, reads its node's commands out of a ConfigMap, and applies them.

Two properties come from that shape rather than from the commands themselves. The rules are
reapplied whenever a pod restarts, so a rebooted node does not silently lose the topology it is
supposed to model — `tc` state does not survive a reboot, and a cluster that quietly stopped being
two zones would be scored as though it still were. And nothing outside the cluster is needed to
run it, so the latency plan is not tied to whoever holds SSH keys.

Plan computation stays in `envs/clusters/kind/topology.py`, which is unit-tested and shared with the kind
path. Only the harvest and the application differ.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "envs" / "clusters" / "kind"))

from topology import ZONE_LABEL, netem_commands  # noqa: E402  (path set above)

NAMESPACE = "mirage-topology"
CONFIGMAP = "interzone-netem-plan"
DAEMONSET = "interzone-netem"
REGISTRY = os.environ.get("MIRAGE_REGISTRY", "").rstrip("/")
IMAGE = os.environ.get("MIRAGE_NETEM_IMAGE") or (f"{REGISTRY}/mirage/netem:alpine3.20-iproute2" if REGISTRY else "")


def worker_inventory() -> tuple[dict[str, str], dict[str, str]]:
    """Node name → internal IP, and node name → zone, for every zoned (worker) node.

    Control planes carry no zone label and host no application workload, so they are absent from
    both maps and thus from the plan.
    """
    nodes = json.loads(subprocess.check_output(["kubectl", "get", "nodes", "-o", "json"], text=True))
    ips: dict[str, str] = {}
    zones: dict[str, str] = {}
    for item in nodes["items"]:
        zone = item["metadata"]["labels"].get(ZONE_LABEL)
        if not zone:
            continue
        name = item["metadata"]["name"]
        internal = next(a["address"] for a in item["status"]["addresses"] if a["type"] == "InternalIP")
        ips[name], zones[name] = internal, zone
    return ips, zones


def manifests(plan: dict[str, list[str]]) -> dict:
    """The ConfigMap carrying the plan and the DaemonSet that applies it."""
    return {
        "apiVersion": "v1",
        "kind": "List",
        "items": [
            {
                "apiVersion": "v1",
                "kind": "Namespace",
                "metadata": {"name": NAMESPACE},
            },
            {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": {"name": CONFIGMAP, "namespace": NAMESPACE},
                "data": {node: "\n".join(commands) + "\n" for node, commands in plan.items()},
            },
            {
                "apiVersion": "apps/v1",
                "kind": "DaemonSet",
                "metadata": {"name": DAEMONSET, "namespace": NAMESPACE},
                "spec": {
                    "selector": {"matchLabels": {"app": DAEMONSET}},
                    "template": {
                        "metadata": {"labels": {"app": DAEMONSET}},
                        "spec": {
                            "hostNetwork": True,
                            "nodeSelector": {},
                            "affinity": {
                                "nodeAffinity": {
                                    "requiredDuringSchedulingIgnoredDuringExecution": {
                                        "nodeSelectorTerms": [
                                            {"matchExpressions": [{"key": ZONE_LABEL, "operator": "Exists"}]}
                                        ]
                                    }
                                }
                            },
                            "containers": [
                                {
                                    "name": "netem",
                                    "image": IMAGE,
                                    "securityContext": {"capabilities": {"add": ["NET_ADMIN"]}},
                                    "env": [
                                        {
                                            "name": "NODE_NAME",
                                            "valueFrom": {"fieldRef": {"fieldPath": "spec.nodeName"}},
                                        }
                                    ],
                                    "command": ["/bin/sh", "-c"],
                                    # `tc qdisc replace` is idempotent, so a restarted pod converges
                                    # rather than stacking a second qdisc on the first. The filters
                                    # are not, hence the delete that precedes them.
                                    "args": [
                                        "set -e\n"
                                        'plan="/plan/$NODE_NAME"\n'
                                        '[ -f "$plan" ] || { echo "no plan for $NODE_NAME"; sleep infinity; }\n'
                                        "tc filter del dev eth0 parent 1:0 2>/dev/null || true\n"
                                        'while read -r cmd; do [ -n "$cmd" ] && $cmd; done < "$plan"\n'
                                        'echo "netem applied on $NODE_NAME:"; tc qdisc show dev eth0\n'
                                        "sleep infinity\n"
                                    ],
                                    "volumeMounts": [{"name": "plan", "mountPath": "/plan"}],
                                }
                            ],
                            "volumes": [{"name": "plan", "configMap": {"name": CONFIGMAP}}],
                        },
                    },
                },
            },
        ],
    }


def main() -> int:
    if not IMAGE:
        print("Set MIRAGE_NETEM_IMAGE or MIRAGE_REGISTRY before applying inter-zone latency", file=sys.stderr)
        return 1
    ips, zones = worker_inventory()
    if not ips:
        print("interzone_latency_remote: no zone-labelled nodes found", file=sys.stderr)
        return 1
    plan = netem_commands(ips, zones=zones)
    if not plan:
        print("interzone_latency_remote: nothing to apply — is only one zone labelled?", file=sys.stderr)
        return 1

    subprocess.run(
        ["kubectl", "apply", "-f", "-"],
        input=json.dumps(manifests(plan)),
        text=True,
        check=True,
        stdout=subprocess.DEVNULL,
    )
    # A pod already running holds the previous plan, so the rollout is what makes a re-run mean
    # anything after the node set or the delay changes.
    subprocess.run(
        ["kubectl", "rollout", "restart", f"daemonset/{DAEMONSET}", "-n", NAMESPACE],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    subprocess.run(
        ["kubectl", "rollout", "status", f"daemonset/{DAEMONSET}", "-n", NAMESPACE, "--timeout=180s"],
        check=True,
    )
    print(f"interzone_latency_remote: applied to {len(plan)} workers ({', '.join(sorted(plan))})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
