"""Two-zone kind topology: node→zone assignment and the inter-zone netem command plan.

Pure functions over the layout in cluster.yaml. scripts/env/interzone_latency.sh applies the plan.
Chaos Mesh is for injected faults, not for this latency.
"""

CLUSTER_NAME = "mirage"
ZONE_LABEL = "topology.kubernetes.io/zone"
ZONES = ("z-a", "z-b")
WORKERS_PER_ZONE = 2
# One-way site delay: 25 ms models a continental multi-location path (~50 ms RTT).
DELAY_MS = 25.0
JITTER_MS = 2.5


def worker_names(workers_per_zone: int = WORKERS_PER_ZONE) -> list[str]:
    """Kind's naming for the workers of cluster.yaml, in declaration order:
    mirage-worker, mirage-worker2, ..."""
    total = workers_per_zone * len(ZONES)
    return [f"{CLUSTER_NAME}-worker" + ("" if i == 0 else str(i + 1)) for i in range(total)]


def zone_assignment(workers_per_zone: int = WORKERS_PER_ZONE) -> dict[str, str]:
    """node name → zone, matching cluster.yaml (first block of workers is z-a, second z-b).
    The control-plane node is unzoned and absent here."""
    names = worker_names(workers_per_zone)
    return {name: ZONES[i // workers_per_zone] for i, name in enumerate(names)}


def netem_commands(
    node_ips: dict[str, str],
    delay_ms: float = DELAY_MS,
    jitter_ms: float = JITTER_MS,
    workers_per_zone: int = WORKERS_PER_ZONE,
    zones: dict[str, str] | None = None,
) -> dict[str, list[str]]:
    """Per-node tc command list adding `delay_ms ± jitter_ms` egress delay toward every node
    of the other zone. Symmetric application on both sides yields ~2× one-way RTT inflation,
    matching how real cross-AZ latency is felt end-to-end.

    node_ips: node name → container IP (from `docker inspect`); unknown nodes are ignored so
    callers can pass the full `docker ps` harvest.

    zones: node name → zone, for a cluster whose node names are not kind's. Defaults to the
    layout `cluster.yaml` declares, where the name alone determines the zone. On a cluster of
    real machines the zone is a label rather than a naming convention, so the caller reads it
    from the API and passes it here.
    """
    zones = zones if zones is not None else zone_assignment(workers_per_zone)
    plan: dict[str, list[str]] = {}
    for node, zone in zones.items():
        if node not in node_ips:
            continue
        cross = [ip for peer, ip in node_ips.items() if zones.get(peer) not in (None, zone)]
        if not cross:
            continue
        cmds = [
            "tc qdisc replace dev eth0 root handle 1: prio bands 4",
            f"tc qdisc replace dev eth0 parent 1:4 handle 40: netem delay {delay_ms}ms {jitter_ms}ms",
        ]
        cmds += [
            f"tc filter add dev eth0 protocol ip parent 1:0 prio 4 u32 match ip dst {ip}/32 flowid 1:4"
            for ip in sorted(cross)
        ]
        plan[node] = cmds
    return plan


if __name__ == "__main__":
    # Emit the plan as `<node>\t<command>` lines for the shell applier.
    # Usage: python3 envs/clusters/kind/topology.py mirage-worker=10.89.0.2 mirage-worker3=10.89.0.4 ...
    import os
    import sys

    ips = dict(arg.split("=", 1) for arg in sys.argv[1:])
    delay = float(os.environ.get("MIRAGE_INTERSITE_DELAY_MS", DELAY_MS))
    jitter = float(os.environ.get("MIRAGE_INTERSITE_JITTER_MS", JITTER_MS))
    for node, cmds in netem_commands(ips, delay, jitter).items():
        for cmd in cmds:
            print(f"{node}\t{cmd}")
