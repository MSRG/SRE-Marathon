"""Ops entrypoints for owner-zone evacuate / restore."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SITES = ROOT / "envs" / "apps" / "astronomy-shop" / "sites.json"
ZONE_KEY = "topology.kubernetes.io/zone"
ROUTING_NS = "mirage-routing"


def run(*args: str, check: bool = True, timeout: int = 330, cwd: str | None = None) -> str:
    result = subprocess.run(list(args), capture_output=True, text=True, timeout=timeout, cwd=cwd)
    if check and result.returncode:
        raise RuntimeError(f"{' '.join(args)}: {result.stderr.strip() or result.stdout.strip()}")
    return result.stdout.strip()


def load_site(site_id: str) -> dict[str, Any]:
    inventory = json.loads(SITES.read_text())
    for site in inventory["sites"]:
        if site["id"] == site_id:
            return site
    known = ", ".join(site["id"] for site in inventory["sites"])
    raise SystemExit(f"unknown site {site_id!r}; expected one of: {known}")


def nodes_in_zone(zone: str) -> list[str]:
    items = json.loads(run("kubectl", "get", "nodes", "-o", "json"))["items"]
    return [node["metadata"]["name"] for node in items if node["metadata"]["labels"].get(ZONE_KEY) == zone]


def router_probe(port: int) -> dict[str, Any]:
    """Read site-router headers without requiring the Locust load-generator pod."""
    name = f"mirage-router-probe-{port}"
    script = (
        "import json,urllib.request;"
        f"r=urllib.request.urlopen('http://mirage-site-router.{ROUTING_NS}.svc.cluster.local:{port}/',timeout=10);"
        "print(json.dumps({'status':r.status,'site':r.headers.get('X-MIRAGE-REQUESTED-SITE'),"
        "'served_by':r.headers.get('X-MIRAGE-SERVED-BY')}))"
    )
    run("kubectl", "delete", "pod", name, "-n", ROUTING_NS, "--ignore-not-found", check=False, timeout=60)
    try:
        output = run(
            "kubectl",
            "run",
            name,
            "--rm",
            "-i",
            "--restart=Never",
            "-n",
            ROUTING_NS,
            "--image=python:3.12.11-alpine3.22",
            "--command",
            "--",
            "python",
            "-c",
            script,
            timeout=120,
        )
    finally:
        run("kubectl", "delete", "pod", name, "-n", ROUTING_NS, "--ignore-not-found", check=False, timeout=60)
    # kubectl run -i may prepend pod status lines; take the last JSON object.
    for line in reversed(output.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            return json.loads(line)
    raise RuntimeError(f"router probe returned no JSON: {output!r}")


def wait_served_by(port: int, role: str, timeout: int = 300) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        try:
            last = router_probe(port)
            if last.get("status") == 200 and last.get("served_by") == role:
                return last
        except (RuntimeError, json.JSONDecodeError, subprocess.TimeoutExpired) as error:
            last = {"error": str(error)}
        time.sleep(5)
    raise RuntimeError(f"timed out waiting for port {port} served_by={role}; last={last}")


def ensure_ha_routing(*, keep_load_generator: bool) -> None:
    """Restore HAProxy healthchecks + failover controllers (inverse of quiet.sh)."""
    sys.path.insert(0, str(ROOT / "envs" / "apps" / "astronomy-shop"))
    from deploy import apply_resources
    from site_profile import load_inventory, router_manifests

    inventory = load_inventory()
    previous = run(
        "kubectl",
        "get",
        "deployment/load-generator",
        "-n",
        inventory.routing_namespace,
        "-o",
        "jsonpath={.spec.replicas}",
        check=False,
    )
    previous_replicas = int(previous or "0")

    # quiet.sh may leave a tcpSocket probe that conflicts with the HTTP probe in the manifest.
    run(
        "kubectl",
        "patch",
        "deployment/mirage-site-router",
        "-n",
        inventory.routing_namespace,
        "--type=json",
        "-p",
        '[{"op":"remove","path":"/spec/template/spec/containers/0/readinessProbe"}]',
        check=False,
        timeout=60,
    )
    apply_resources(router_manifests(inventory))
    run(
        "kubectl",
        "rollout",
        "status",
        "deployment/mirage-site-router",
        "-n",
        inventory.routing_namespace,
        "--timeout=180s",
        timeout=200,
    )
    run(
        "kubectl",
        "scale",
        "deployment/site-failover-z-a",
        "deployment/site-failover-z-b",
        "-n",
        inventory.routing_namespace,
        "--replicas=1",
        timeout=60,
    )
    target = 1 if keep_load_generator else previous_replicas
    run(
        "kubectl",
        "scale",
        "deployment/load-generator",
        "-n",
        inventory.routing_namespace,
        f"--replicas={target}",
        timeout=60,
    )
    print(
        f"ha-routing: router healthchecks on, failover controllers=1, load-generator={target}",
        flush=True,
    )


def evacuate(site_id: str, *, ensure_ha: bool, keep_load_generator: bool, wait: bool) -> None:
    site = load_site(site_id)
    zone = site["owner_zone"]
    if ensure_ha:
        ensure_ha_routing(keep_load_generator=keep_load_generator)
    nodes = nodes_in_zone(zone)
    if not nodes:
        raise SystemExit(f"no nodes labeled {ZONE_KEY}={zone}")
    print(f"evacuate {site_id}: cordon+drain {', '.join(nodes)}", flush=True)
    for node in nodes:
        run("kubectl", "cordon", node, timeout=60)
    for node in nodes:
        run(
            "kubectl",
            "drain",
            node,
            "--ignore-daemonsets",
            "--delete-emptydir-data",
            "--force",
            "--disable-eviction",
            "--timeout=300s",
            timeout=330,
        )
    if wait:
        probe = wait_served_by(site["listener_port"], "dr")
        print(f"evacuate {site_id}: listener :{site['listener_port']} -> {probe}", flush=True)
    print(
        f"evacuate {site_id}: done (owner zone {zone} drained; restore with scripts/env/restore-zone.sh {site_id})",
        flush=True,
    )


def owner_state_ready(site: dict[str, Any]) -> bool:
    namespace = site["state_namespace"]
    try:
        cluster = json.loads(
            run("kubectl", "get", "cluster.postgresql.cnpg.io/postgresql", "-n", namespace, "-o", "json")
        )
        owner_valkey = json.loads(run("kubectl", "get", "statefulset/valkey-owner", "-n", namespace, "-o", "json"))
        owner_broker = json.loads(
            run(
                "kubectl",
                "get",
                "pod",
                "-n",
                namespace,
                "-l",
                "strimzi.io/pool-name=broker-owner",
                "-o",
                "json",
            )
        )
    except RuntimeError:
        return False
    broker_ready = any(
        any(c.get("type") == "Ready" and c.get("status") == "True" for c in pod.get("status", {}).get("conditions", []))
        for pod in owner_broker.get("items", [])
    )
    return (
        cluster.get("status", {}).get("readyInstances") == 2
        and owner_valkey.get("status", {}).get("readyReplicas") == 1
        and broker_ready
    )


def restore(site_id: str, *, wait: bool) -> None:
    site = load_site(site_id)
    zone = site["owner_zone"]
    nodes = nodes_in_zone(zone)
    print(f"restore {site_id}: uncordon {', '.join(nodes) or '(none)'}", flush=True)
    for node in nodes:
        run("kubectl", "uncordon", node, timeout=60)

    print(f"restore {site_id}: waiting for owner-zone state pods", flush=True)
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        if owner_state_ready(site):
            break
        time.sleep(5)
    else:
        raise RuntimeError(f"{site_id} owner state did not become ready after uncordon")

    # Failover controller may have scaled the active stack to 0; failback restores replicas.
    run(
        "uv",
        "run",
        "python",
        "failback.py",
        site_id,
        timeout=900,
        cwd=str(ROOT / "envs" / "apps" / "astronomy-shop"),
    )
    if wait:
        probe = wait_served_by(site["listener_port"], "active")
        print(f"restore {site_id}: listener :{site['listener_port']} -> {probe}", flush=True)
    print(f"restore {site_id}: done", flush=True)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    ev = sub.add_parser("evacuate", help="cordon+drain a site's owner zone; wait for router DR")
    ev.add_argument("site", help="site id from sites.json (z-a or z-b)")
    ev.add_argument("--no-ensure-ha", action="store_true", help="skip restoring HAProxy checks/failover")
    ev.add_argument("--with-load", action="store_true", help="leave Locust load-generator at 1")
    ev.add_argument("--no-wait", action="store_true", help="do not wait for served_by=dr")

    rs = sub.add_parser("restore", help="uncordon owner zone and run controlled failback")
    rs.add_argument("site", help="site id from sites.json (z-a or z-b)")
    rs.add_argument("--no-wait", action="store_true", help="do not wait for served_by=active")

    args = parser.parse_args(argv)
    if args.command == "evacuate":
        evacuate(
            args.site,
            ensure_ha=not args.no_ensure_ha,
            keep_load_generator=args.with_load,
            wait=not args.no_wait,
        )
    else:
        restore(args.site, wait=not args.no_wait)


if __name__ == "__main__":
    main()
