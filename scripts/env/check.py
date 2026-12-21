#!/usr/bin/env python3
"""Host/cluster preflight for the MIRAGE two-zone environment — read-only, stdlib-only
(must run before any venv exists, on either build host). Backs `/env check`.

Reports: required binaries, Docker daemon resources vs. the host floor (≥ 8 CPU /
≥ 24 GB — on darwin this measures the Docker Desktop VM, the real kind budget), cluster
presence, zone labels. Exit 1 when blocked; never installs, never mutates.

`MARATHON_ENV` picks which cluster is being checked. The default `kind` is the local cluster of
containers on this host, where the host's own Docker budget *is* the cluster's budget. `kubeadm`
is a cluster of real machines: this host contributes nothing to it, so the Docker and kind checks
are not merely skipped but meaningless, and headroom is read from the nodes themselves.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ENVIRONMENT = os.environ.get("MARATHON_ENV", "kind")
FLOOR_CPU = 8
FLOOR_MEM_GB = 24
BINARIES = ("docker", "kind", "kubectl", "helm", "uv")
KUBEADM_BINARIES = ("kubectl", "helm", "uv")
VERSION_ARGS = {
    "kubectl": ("version", "--client=true", "--output=yaml"),
    "uv": ("--version",),
}
CLUSTER = "mirage"
ZONE_LABEL = "topology.kubernetes.io/zone"
TELEMETRY_NAMESPACE = "observe-agent"
ROUTING_NAMESPACE = "mirage-routing"
COLLECTOR_ALIAS = "otel-agent-collector.observe-agent.svc.cluster.local"
APPS_DIR = Path(__file__).parents[2] / "envs" / "apps"
SITE_INVENTORY = APPS_DIR / "astronomy-shop" / "sites.json"
SINGLE_SITE_APPS = {"ob": "online-boutique", "tt": "train-ticket"}
MIN_HEADROOM = 0.20
TELEMETRY_SERVICES = {
    "agent-prometheus-alertmanager",
    "agent-prometheus-server",
    "jaeger-collector",
    "jaeger-query",
    "loki-gateway",
    "otel-agent-collector",
}


def sites() -> tuple[dict[str, object], ...]:
    return tuple(json.loads(SITE_INVENTORY.read_text())["sites"])


def run(cmd: list[str], timeout: int = 15) -> str | None:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return res.stdout.strip() if res.returncode == 0 else None


def app_namespace(app: str, site: str | None) -> str:
    name = SINGLE_SITE_APPS[app]
    profile = APPS_DIR / name / f"mirage-{name}.json"
    metadata = json.loads(profile.read_text())
    if site is None:
        return metadata["Namespace"]
    return metadata["Deployment Profile"]["sites"][site]


def check_telemetry(blockers: list[str], namespaces: list[str]) -> None:
    pods = run(["kubectl", "get", "pods", "-n", TELEMETRY_NAMESPACE, "-o", "json"], timeout=20)
    if pods is None:
        print(f"  --      telemetry namespace '{TELEMETRY_NAMESPACE}' not deployed")
        return

    pod_items = json.loads(pods)["items"]
    ready = [
        item
        for item in pod_items
        if item["status"].get("phase") == "Running"
        and any(
            condition["type"] == "Ready" and condition["status"] == "True"
            for condition in item["status"].get("conditions", [])
        )
    ]
    if pod_items and len(ready) == len(pod_items):
        print(f"  ok      telemetry {len(ready)}/{len(pod_items)} pods Ready")
    else:
        print(f"  BAD     telemetry {len(ready)}/{len(pod_items)} pods Ready")
        blockers.append("agent telemetry pods unhealthy")

    pvcs = run(["kubectl", "get", "pvc", "-n", TELEMETRY_NAMESPACE, "-o", "json"], timeout=20)
    if pvcs is None:
        print("  BAD     telemetry PVC query failed")
        blockers.append("agent telemetry PVC query failed")
    else:
        pvc_items = json.loads(pvcs)["items"]
        bound = [item for item in pvc_items if item["status"].get("phase") == "Bound"]
        if pvc_items and len(bound) == len(pvc_items):
            print(f"  ok      telemetry {len(bound)}/{len(pvc_items)} PVCs Bound")
        else:
            print(f"  BAD     telemetry {len(bound)}/{len(pvc_items)} PVCs Bound")
            blockers.append("agent telemetry PVCs unhealthy")

    services = run(["kubectl", "get", "services", "-n", TELEMETRY_NAMESPACE, "-o", "json"], timeout=20)
    if services is None:
        print("  BAD     telemetry service query failed")
        blockers.append("agent telemetry service query failed")
    else:
        service_names = {item["metadata"]["name"] for item in json.loads(services)["items"]}
        missing = sorted(TELEMETRY_SERVICES - service_names)
        if missing:
            print(f"  BAD     telemetry missing services: {', '.join(missing)}")
            blockers.append("agent telemetry services missing")
        else:
            print("  ok      telemetry query and ingest services present")

    for namespace in namespaces:
        deployments = run(["kubectl", "get", "deployments", "-n", namespace, "-o", "json"], timeout=20)
        if not deployments or not json.loads(deployments)["items"]:
            continue
        alias = run(["kubectl", "get", "service", "otel-collector", "-n", namespace, "-o", "json"], timeout=20)
        external_name = json.loads(alias)["spec"].get("externalName") if alias else None
        if external_name != COLLECTOR_ALIAS:
            print(f"  BAD     {namespace} OTLP route is {external_name or 'missing'}")
            blockers.append(f"{namespace} OTLP route is wrong")
            return
    print("  ok      all app-stack OTLP routes point to agent collector")


def ready_pods(namespace: str, label: str, blockers: list[str], *, required: bool = False) -> None:
    output = run(["kubectl", "get", "pods", "-n", namespace, "-o", "json"], timeout=20)
    if output is None:
        if required:
            print(f"  BAD     cannot read Pods in {namespace}")
            blockers.append(f"{label} namespace unavailable")
        else:
            print(f"  --      {label} namespace '{namespace}' not deployed")
        return
    items = json.loads(output)["items"]
    ready = [
        item
        for item in items
        if item["status"].get("phase") == "Running"
        and any(
            condition["type"] == "Ready" and condition["status"] == "True"
            for condition in item["status"].get("conditions", [])
        )
    ]
    if items and len(ready) == len(items):
        print(f"  ok      {label} {len(ready)}/{len(items)} pods Ready")
    else:
        print(f"  BAD     {label} {len(ready)}/{len(items)} pods Ready")
        blockers.append(f"{label} pods unhealthy")


def check_app(blockers: list[str]) -> None:
    for site in sites():
        site_id = str(site["id"])
        for namespace_key, zone_key, role in (
            ("active_namespace", "owner_zone", "active"),
            ("dr_namespace", "dr_zone", "dr"),
        ):
            namespace = str(site[namespace_key])
            expected_zone = str(site[zone_key])
            ready_pods(namespace, f"{site_id}-{role}", blockers)
            pods = run(["kubectl", "get", "pods", "-n", namespace, "-o", "json"], timeout=20)
            misplaced = []
            for pod in json.loads(pods or '{"items": []}')["items"]:
                if pod["metadata"].get("deletionTimestamp"):
                    continue
                node_name = pod["spec"].get("nodeName")
                node = run(["kubectl", "get", "node", node_name, "-o", "json"]) if node_name else None
                zone = json.loads(node)["metadata"]["labels"].get(ZONE_LABEL) if node else None
                if zone != expected_zone:
                    misplaced.append(pod["metadata"]["name"])
            if misplaced:
                print(f"  BAD     {site_id}-{role} pods outside {expected_zone}: {', '.join(misplaced)}")
                blockers.append(f"{site_id}-{role} placement wrong")

        state_namespace = str(site["state_namespace"])
        postgres = run(
            [
                "kubectl",
                "get",
                "cluster.postgresql.cnpg.io/postgresql",
                "-n",
                state_namespace,
                "-o",
                "json",
            ],
            timeout=20,
        )
        kafka = run(
            [
                "kubectl",
                "get",
                "kafka.kafka.strimzi.io/kafka",
                "-n",
                state_namespace,
                "-o",
                "json",
            ],
            timeout=20,
        )
        postgres_data = json.loads(postgres) if postgres else {}
        primary = postgres_data.get("status", {}).get("currentPrimary")
        primary_pod = run(["kubectl", "get", "pod", primary, "-n", state_namespace, "-o", "json"]) if primary else None
        primary_node = json.loads(primary_pod)["spec"].get("nodeName") if primary_pod else None
        node = run(["kubectl", "get", "node", primary_node, "-o", "json"]) if primary_node else None
        primary_zone = json.loads(node)["metadata"]["labels"].get(ZONE_LABEL) if node else None
        postgres_ready = (
            postgres_data.get("status", {}).get("readyInstances") == 2 and primary_zone == site["owner_zone"]
        )
        kafka_ready = bool(
            kafka
            and any(
                condition["type"] == "Ready" and condition["status"] == "True"
                for condition in json.loads(kafka)["status"].get("conditions", [])
            )
        )
        valkey_ready = all(
            bool(
                (
                    stateful := run(
                        ["kubectl", "get", f"statefulset/valkey-{member}", "-n", state_namespace, "-o", "json"]
                    )
                )
                and json.loads(stateful)["status"].get("readyReplicas") == 1
            )
            for member in ("owner", "dr")
        )
        if postgres_ready and kafka_ready and valkey_ready:
            print(f"  ok      {site_id} state domain ready; PostgreSQL primary in owner zone")
        else:
            print(f"  BAD     {site_id} state postgres={postgres_ready} valkey={valkey_ready} kafka={kafka_ready}")
            blockers.append(f"{site_id} state domain unhealthy")

    ready_pods(ROUTING_NAMESPACE, "site routing", blockers)
    load_replicas = run(
        [
            "kubectl",
            "get",
            "deployment/load-generator",
            "-n",
            ROUTING_NAMESPACE,
            "-o",
            "jsonpath={.spec.replicas}",
        ]
    )
    if load_replicas in (None, "", "0"):
        # quiet.sh leaves Locust at 0; do not mutate the cluster just to probe listeners.
        print("  --      site listeners not probed (load-generator replicas=0; use noisy.sh or curl :8081/:8082)")
    else:
        probe = run(
            [
                "kubectl",
                "exec",
                "-n",
                ROUTING_NAMESPACE,
                "deployment/load-generator",
                "--",
                "python",
                "-c",
                (
                    "import requests;"
                    "assert requests.get('http://mirage-site-router:8081/',timeout=5).headers"
                    ".get('X-MIRAGE-REQUESTED-SITE')=='z-a';"
                    "assert requests.get('http://mirage-site-router:8082/',timeout=5).headers"
                    ".get('X-MIRAGE-REQUESTED-SITE')=='z-b'"
                ),
            ],
            timeout=20,
        )
        if probe is None:
            print("  BAD     explicit site listeners failed")
            blockers.append("site listeners unhealthy")
        else:
            print("  ok      explicit z-a/z-b listeners route to owner stacks")


def memory_bytes(value: str) -> float:
    units = {
        "B": 1,
        "kB": 1000,
        "KB": 1000,
        "KiB": 1024,
        "MB": 1000**2,
        "MiB": 1024**2,
        "GB": 1000**3,
        "GiB": 1024**3,
    }
    match = re.fullmatch(r"([0-9.]+)\s*([A-Za-z]+)", value)
    if not match:
        raise ValueError(f"unknown memory quantity: {value}")
    return float(match.group(1)) * units[match.group(2)]


def check_headroom(total_bytes: float, blockers: list[str]) -> None:
    output = run(
        [
            "docker",
            "stats",
            "--no-stream",
            "--format",
            "{{json .}}",
            *[f"{CLUSTER}-{name}" for name in ("control-plane", "worker", "worker2", "worker3", "worker4")],
        ],
        timeout=30,
    )
    if not output:
        print("  BAD     cluster memory headroom unavailable")
        blockers.append("memory headroom unavailable")
        return
    used = sum(memory_bytes(json.loads(line)["MemUsage"].split("/", 1)[0].strip()) for line in output.splitlines())
    headroom = (total_bytes - used) / total_bytes
    print(
        f"  {'ok  ' if headroom >= MIN_HEADROOM else 'LOW '}    headroom {headroom:.1%} ({used / 1024**3:.1f} GB used)"
    )
    if headroom < MIN_HEADROOM:
        blockers.append(f"memory headroom {headroom:.1%} below {MIN_HEADROOM:.0%}")


def check_node_headroom(blockers: list[str]) -> None:
    """Worker memory headroom read from the nodes, for a cluster this host is not part of.

    The worst node rather than the sum: a pod is scheduled onto one node, so the tightest worker
    is what actually refuses the next replica.
    """
    output = run(["kubectl", "top", "nodes", "--no-headers"], timeout=30)
    if not output:
        print("  BAD     node memory headroom unavailable (is metrics-server ready?)")
        blockers.append("node headroom unavailable")
        return
    percents = [int(fields[4].rstrip("%")) for fields in map(str.split, output.splitlines()) if len(fields) >= 5]
    if not percents:
        print("  BAD     node memory headroom unreadable")
        blockers.append("node headroom unreadable")
        return
    headroom = 1 - max(percents) / 100
    print(f"  {'ok  ' if headroom >= MIN_HEADROOM else 'LOW '}    headroom {headroom:.1%} on the tightest node")
    if headroom < MIN_HEADROOM:
        blockers.append(f"node memory headroom {headroom:.1%} below {MIN_HEADROOM:.0%}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--host-only", action="store_true", help="check tools and host resources, ignoring old cluster health"
    )
    parser.add_argument(
        "--app",
        action="append",
        choices=("as", *SINGLE_SITE_APPS),
        help="check this application, repeatable (default: as)",
    )
    parser.add_argument("--site", choices=("z-a", "z-b"), help="site to check for OB or TT")
    args = parser.parse_args(argv)
    blockers: list[str] = []
    print(f"MIRAGE /env check — {ENVIRONMENT} preflight")

    for b in BINARIES if ENVIRONMENT == "kind" else KUBEADM_BINARIES:
        path = shutil.which(b)
        if path:
            version = run([b, *VERSION_ARGS.get(b, ("version",))]) or ""
            print(f"  ok      {b:8} {version.splitlines()[0][:60] if version else path}")
        else:
            print(f"  MISSING {b:8} → README.md, step 0 (the host)")
            blockers.append(f"{b} not installed")

    data: dict = {}
    if ENVIRONMENT == "kind":
        info = run(["docker", "info", "--format", "{{json .}}"], timeout=30)
        # A stopped daemon can still yield client-side JSON (exit 0) with zeroed server fields.
        data = json.loads(info) if info else {}
        cpus, mem_gb = data.get("NCPU", 0), data.get("MemTotal", 0) / 1024**3
        if cpus == 0:
            print("  MISSING docker daemon not running (start Docker, then re-check)")
            blockers.append("docker daemon not running")
        else:
            ok = cpus >= FLOOR_CPU and mem_gb >= FLOOR_MEM_GB
            print(
                f"  {'ok  ' if ok else 'LOW '}    floor    {cpus} CPU / {mem_gb:.1f} GB (need ≥{FLOOR_CPU} / ≥{FLOOR_MEM_GB}; darwin: sizes the Docker Desktop VM)"
            )
            if not ok:
                blockers.append(f"host floor: {cpus} CPU / {mem_gb:.1f} GB")

    if args.host_only:
        if blockers:
            print(f"BLOCKED: {'; '.join(blockers)}")
            return 1
        print("HOST READY")
        return 0

    if ENVIRONMENT == "kind":
        clusters = run(["kind", "get", "clusters"]) if shutil.which("kind") else None
        present = bool(clusters and CLUSTER in clusters.split())
    else:
        present = run(["kubectl", "get", "nodes", "-o", "name"], timeout=20) is not None
    if present:
        print(f"  ok      cluster  reachable ({ENVIRONMENT})")
        nodes = run(["kubectl", "get", "nodes", "-o", "json"], timeout=20)
        if nodes:
            by_zone: dict[str, int] = {}
            for item in json.loads(nodes)["items"]:
                zone = item["metadata"]["labels"].get(ZONE_LABEL)
                if zone:
                    by_zone[zone] = by_zone.get(zone, 0) + 1
            if by_zone.get("z-a") == 2 and by_zone.get("z-b") == 2:
                print(f"  ok      zones    {by_zone}")
            else:
                print(f"  BAD     zones    {by_zone or 'no zone labels'} (want z-a:2 z-b:2)")
                blockers.append("zone labels wrong — recreate via scripts/env/up.sh")
        apps = set(args.app or ("as",))
        secondary = {app: app_namespace(app, args.site) for app in SINGLE_SITE_APPS if app in apps}
        namespaces = list(secondary.values())
        if "as" in apps:
            namespaces.extend(str(site[key]) for site in sites() for key in ("active_namespace", "dr_namespace"))
        check_telemetry(blockers, namespaces)
        if "as" in apps:
            check_app(blockers)
        for app, namespace in secondary.items():
            ready_pods(namespace, app, blockers, required=True)
        # Temporary: fault-control checks return with the failure-injection commit.
        if ENVIRONMENT == "kind":
            check_headroom(data.get("MemTotal", 0), blockers)
        else:
            check_node_headroom(blockers)
    elif ENVIRONMENT == "kind":
        print(f"  --      cluster  '{CLUSTER}' not created yet (scripts/env/up.sh once host is ready)")
    else:
        print("  BAD     cluster  unreachable — is KUBECONFIG pointing at the cluster?")
        blockers.append("cluster unreachable")

    if blockers:
        print(f"BLOCKED: {'; '.join(blockers)}")
        return 1
    print("READY")
    return 0


if __name__ == "__main__":
    sys.exit(main())
