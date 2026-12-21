import json
import subprocess
from pathlib import Path
from typing import Any

NAMESPACE = "observe-agent"
SITE_INVENTORY = Path(__file__).parents[1] / "apps" / "astronomy-shop" / "sites.json"


def run_json(command: list[str]) -> dict[str, Any]:
    return json.loads(subprocess.check_output(command, text=True))


def main() -> None:
    inventory = json.loads(SITE_INVENTORY.read_text())
    sites = inventory["sites"]
    groups = {
        "telemetry": {NAMESPACE},
        "routing": {inventory["routing_namespace"]},
        "application": {namespace for site in sites for namespace in (site["active_namespace"], site["dr_namespace"])},
        "state": {site["state_namespace"] for site in sites},
    }
    measured_namespaces = set().union(*groups.values())
    nodes = run_json(["kubectl", "get", "nodes", "--output", "json"])["items"]
    pods = [
        pod
        for node in nodes
        for pod in run_json(
            ["kubectl", "get", "--raw", f"/api/v1/nodes/{node['metadata']['name']}/proxy/stats/summary"]
        ).get("pods", [])
        if pod["podRef"]["namespace"] in measured_namespaces
    ]
    usage = [
        {
            "name": pod["podRef"]["name"],
            "namespace": pod["podRef"]["namespace"],
            "cpu_m": round(
                sum(container.get("cpu", {}).get("usageNanoCores") or 0 for container in pod.get("containers", []))
                / 1_000_000,
                1,
            ),
            "memory_mib": round(
                sum(container.get("memory", {}).get("workingSetBytes") or 0 for container in pod.get("containers", []))
                / 1024**2,
                1,
            ),
        }
        for pod in pods
    ]
    docker = run_json(["docker", "info", "--format", "{{json .}}"])
    pvcs = run_json(["kubectl", "get", "pvc", "--namespace", NAMESPACE, "--output", "json"])["items"]
    volume_usage = {
        volume["pvcRef"]["name"]: {
            "capacity_mib": round((volume.get("capacityBytes") or 0) / 1024**2, 1),
            "used_mib": round((volume.get("usedBytes") or 0) / 1024**2, 1),
        }
        for pod in pods
        for volume in pod.get("volume", [])
        if volume.get("pvcRef")
    }
    result = {
        "docker_vm": {
            "cpu": docker["NCPU"],
            "memory_gib": round(docker["MemTotal"] / 1024**3, 1),
        },
        "profile": {
            name: {
                "cpu_m": round(sum(pod["cpu_m"] for pod in usage if pod["namespace"] in namespaces), 1),
                "memory_mib": round(sum(pod["memory_mib"] for pod in usage if pod["namespace"] in namespaces), 1),
                "pods": sorted(
                    [pod for pod in usage if pod["namespace"] in namespaces],
                    key=lambda pod: (pod["namespace"], pod["name"]),
                ),
            }
            for name, namespaces in groups.items()
        },
        "telemetry_storage": {
            "pvcs": {
                pvc["metadata"]["name"]: {
                    "allocated": pvc["status"].get("capacity", {}).get("storage"),
                    **volume_usage.get(pvc["metadata"]["name"], {}),
                }
                for pvc in pvcs
            },
        },
    }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
