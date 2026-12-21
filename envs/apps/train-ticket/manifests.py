"""Render Train Ticket's Kubernetes manifests from upstream's sample at the pinned tree.

Upstream (FudanSELab/train-ticket, subtree `train-ticket/` in the services monorepo) ships no
chart: `deploy.yaml.sample` holds 46 identically shaped Deployments and `svc.yaml` 44 Services,
plus three infrastructure charts whose replica counts are partly hard-coded. This module reads
those two files and transforms them — the namespace, the zone selector, the labels the harness
selects on, the memory limits, the javaagent on every Java pod — and renders the single-replica
infrastructure (MySQL, Nacos, RabbitMQ), the 25 MySQL Secrets the upstream script would
generate, and our own Locust workload in-tree. Every per-service fact is computed from the
pinned input, never transcribed, and the renderer fails loudly when that input drifts.

Pure: no subprocess, no cluster. `deploy.py` owns the checkout path and the pin check.
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

PROFILE_DIR = Path(__file__).resolve().parent
METADATA = PROFILE_DIR / "mirage-train-ticket.json"
LOCUSTFILE = PROFILE_DIR / "workload" / "locustfile.py"
UPSTREAM_YAMLS = Path("train-ticket/deployment/kubernetes-manifests/quickstart-k8s/yamls")
DEPLOYMENTS_FILE = "deploy.yaml.sample"
SERVICES_FILE = "svc.yaml"
# Two upstream Deployments have no Service, no gateway route, and no caller.
ORPHANS = frozenset({"ts-food-delivery-service", "ts-wait-order-service"})

APP = "train-ticket"
GATEWAY = "ts-gateway-service"
DASHBOARD = "ts-ui-dashboard"
WORKLOAD_DRIVER = "locust"
ZONE_KEY = "topology.kubernetes.io/zone"
COLLECTOR_ENDPOINT = "otel-collector:4317"

JAVA_AGENT_IMAGE = "ghcr.io/open-telemetry/opentelemetry-operator/autoinstrumentation-java:2.31.1"
MYSQL_IMAGE = "mysql:5.7.44"
NACOS_IMAGE = "nacos/nacos-server:2.0.1"
RABBITMQ_IMAGE = "codewisdom/rabbitmq:3"
LOCUST_IMAGE = "locustio/locust:2.14.2"
# Upstream's `hack/deploy/utils.sh` defaults for the application database; the schema is created
# by every service's `ddl-auto: update`, so an empty `ts` database is enough.
MYSQL = {"host": "mysql", "port": "3306", "database": "ts", "user": "ts", "password": "Ts_123456"}
MYSQL_MAX_CONNECTIONS = 1000
# kind's containerd runs containers with an unlimited open-files ulimit (1,073,741,816); mysqld and
# the Erlang VM size per-descriptor tables from it and are OOM-killed at any memory limit, and
# mysqld's own --open-files-limit does not help, so both run behind a shell that lowers the ulimit.
OPEN_FILES_LIMIT = 65536
# This host's disk is slow at fsync, not busy: InnoDB flushes its log once a second and skips the
# doublewrite buffer, and the redo logs are small, so schema creation by 25 services stays quick.
MYSQL_FLAGS = (
    f"--max_connections={MYSQL_MAX_CONNECTIONS} --performance_schema=OFF "
    "--innodb_flush_log_at_trx_commit=0 --innodb_doublewrite=0 --innodb_log_file_size=16M"
)
MYSQL_VOLUME = "mysql-data"
MYSQL_VOLUME_SIZE = "5Gi"
# The Erlang VM sizes its allocators per scheduler and its watermark from host memory (58 GB here).
RABBITMQ_ERL_ARGS = "+S 2:2"
RABBITMQ_WATERMARK = "512MiB"
# The image command's -Xmx (200m; the gateway 1024m) wins over JAVA_TOOL_OPTIONS, so the memory
# lever is the container limit: about 500 MiB resident per Java pod with the agent.
MEMORY_LIMIT = "1Gi"
GATEWAY_MEMORY_LIMIT = "2Gi"
LOCUST_USERS = 5
LOCUST_SPAWN_RATE = 1


class RenderError(RuntimeError):
    """The upstream sample no longer has the shape this renderer was written against."""


@dataclass(frozen=True)
class Upstream:
    deployments: list[dict[str, Any]]
    services: list[dict[str, Any]]


def load_profile() -> dict[str, Any]:
    return json.loads(METADATA.read_text())["Deployment Profile"]


def load_upstream(checkout: Path) -> Upstream:
    """The two upstream files, read from the services monorepo checkout."""
    yamls = checkout / UPSTREAM_YAMLS
    deployments = [doc for doc in yaml.safe_load_all((yamls / DEPLOYMENTS_FILE).read_text()) if doc]
    services = [doc for doc in yaml.safe_load_all((yamls / SERVICES_FILE).read_text()) if doc]
    return Upstream(deployments, services)


def _container(deployment: dict[str, Any]) -> dict[str, Any]:
    (container,) = deployment["spec"]["template"]["spec"]["containers"]
    return container


def _name(resource: dict[str, Any]) -> str:
    return resource["metadata"]["name"]


def check_invariants(upstream: Upstream, profile: dict[str, Any]) -> None:
    """Refuse an upstream sample that drifted from what the profile and the transform assume."""
    kept = [d for d in upstream.deployments if _name(d) not in ORPHANS]
    if any(doc["kind"] != "Deployment" for doc in upstream.deployments):
        raise RenderError(f"{DEPLOYMENTS_FILE} holds something other than Deployments")
    if any(doc["kind"] != "Service" for doc in upstream.services):
        raise RenderError(f"{SERVICES_FILE} holds something other than Services")
    names = sorted(_name(d) for d in kept)
    if names != sorted(profile["services"]):
        raise RenderError(f"upstream Deployments minus the orphans are not the profile's services: {names}")
    if sorted(_name(s) for s in upstream.services) != names:
        raise RenderError("upstream Services do not match the kept Deployments one to one")
    java = set(names) - set(profile["non_java"])
    for deployment in kept:
        spec = deployment["spec"]["template"]["spec"]
        if len(spec["containers"]) != 1 or set(spec) != {"containers"} or deployment["spec"]["replicas"] != 1:
            raise RenderError(f"{_name(deployment)} is not one plain single-replica container")
        container = _container(deployment)
        if len(container["ports"]) != 1 or container["imagePullPolicy"] != "IfNotPresent":
            raise RenderError(f"{_name(deployment)} has an unexpected port or pull policy")
        if _name(deployment) in java and "readinessProbe" not in container:
            raise RenderError(f"{_name(deployment)} is Java but has no readiness probe")


def _labels(name: str) -> dict[str, str]:
    return {"app": name, "app.kubernetes.io/name": name, "app.kubernetes.io/part-of": APP}


def _metadata(name: str, namespace: str) -> dict[str, Any]:
    return {"name": name, "namespace": namespace, "labels": _labels(name)}


def _env(pairs: dict[str, str]) -> list[dict[str, str]]:
    return [{"name": key, "value": value} for key, value in pairs.items()]


def java_agent_env(name: str, namespace: str) -> dict[str, str]:
    """The javaagent's configuration, explicit where its defaults fail silently.

    The agent defaults to HTTP/protobuf and a 60-second metric interval; the collector listens on
    gRPC 4317 and the alert rules use two-minute rate windows. The JVM is 8u111 and not
    container-aware, so the GC and JIT thread counts are capped for an eight-CPU host.
    """
    return {
        "JAVA_TOOL_OPTIONS": "-javaagent:/otel/javaagent.jar -XX:ParallelGCThreads=2 -XX:CICompilerCount=2",
        "OTEL_SERVICE_NAME": name,
        "OTEL_EXPORTER_OTLP_ENDPOINT": f"http://{COLLECTOR_ENDPOINT}",
        "OTEL_EXPORTER_OTLP_PROTOCOL": "grpc",
        "OTEL_RESOURCE_ATTRIBUTES": f"k8s.namespace.name={namespace}",
        "OTEL_TRACES_EXPORTER": "otlp",
        "OTEL_METRICS_EXPORTER": "otlp",
        "OTEL_LOGS_EXPORTER": "none",
        "OTEL_METRIC_EXPORT_INTERVAL": "15000",
    }


def transform_deployment(upstream: dict[str, Any], namespace: str, zone: str, java: bool) -> dict[str, Any]:
    """Upstream's Deployment placed in our namespace and zone, labelled, limited, and instrumented."""
    name = _name(upstream)
    container = dict(_container(upstream))
    container.pop("env", None)  # NODE_IP: set upstream, read by nothing
    limits = dict(container["resources"]["limits"])
    limits["memory"] = GATEWAY_MEMORY_LIMIT if name == GATEWAY else MEMORY_LIMIT
    container["resources"] = {**container["resources"], "limits": limits}
    pod: dict[str, Any] = {"nodeSelector": {ZONE_KEY: zone}}
    if java:
        container["env"] = _env(java_agent_env(name, namespace))
        container["volumeMounts"] = [{"name": "otel-agent", "mountPath": "/otel"}]
        pod["volumes"] = [{"name": "otel-agent", "emptyDir": {}}]
        pod["initContainers"] = [
            {
                "name": "otel-agent",
                "image": JAVA_AGENT_IMAGE,
                "command": ["cp", "/javaagent.jar", "/otel/javaagent.jar"],
                "volumeMounts": [{"name": "otel-agent", "mountPath": "/otel"}],
            }
        ]
    pod["containers"] = [container]
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": _metadata(name, namespace),
        "spec": {
            "replicas": 1,
            "selector": upstream["spec"]["selector"],
            "template": {"metadata": {"labels": _labels(name)}, "spec": pod},
        },
    }


def transform_service(upstream: dict[str, Any], namespace: str) -> dict[str, Any]:
    """Upstream's Service as a ClusterIP: kind has no node-port ingress the benchmark uses."""
    ports = [{key: value for key, value in port.items() if key != "nodePort"} for port in upstream["spec"]["ports"]]
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": _metadata(_name(upstream), namespace),
        "spec": {"ports": ports, "selector": upstream["spec"]["selector"]},
    }


def secret_names(deployments: list[dict[str, Any]]) -> list[str]:
    """The `ts-<x>-mysql` Secrets the kept Deployments reference, in Deployment order."""
    names = []
    for deployment in deployments:
        for source in _container(deployment).get("envFrom", []):
            if "secretRef" in source:
                names.append(source["secretRef"]["name"])
    return names


def mysql_secret(name: str, namespace: str, mysql: dict[str, str]) -> dict[str, Any]:
    """One Secret keyed the way upstream's `hack/deploy/gen-mysql-secret.sh` keys it.

    `ts-consign-price-mysql` becomes `CONSIGN_PRICE_MYSQL_{HOST,PORT,DATABASE,USER,PASSWORD}`:
    the middle of the name upper-cased with `-` as `_`. The values are the in-tree database's.
    """
    prefix = name.removeprefix("ts-").removesuffix("-mysql").upper().replace("-", "_") + "_MYSQL_"
    data = {f"{prefix}{key.upper()}": value for key, value in mysql.items()}
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": _metadata(name, namespace),
        "type": "Opaque",
        "stringData": data,
    }


def _config_map(name: str, namespace: str, data: dict[str, str]) -> dict[str, Any]:
    return {"apiVersion": "v1", "kind": "ConfigMap", "metadata": _metadata(name, namespace), "data": data}


def _service(name: str, namespace: str, ports: dict[str, int]) -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": _metadata(name, namespace),
        "spec": {"ports": [{"name": key, "port": value} for key, value in ports.items()], "selector": {"app": name}},
    }


def _deployment(name: str, namespace: str, zone: str, container: dict[str, Any], **pod: Any) -> dict[str, Any]:
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": _metadata(name, namespace),
        "spec": {
            "replicas": 1,
            "selector": {"matchLabels": {"app": name}},
            "template": {
                "metadata": {"labels": _labels(name)},
                "spec": {"nodeSelector": {ZONE_KEY: zone}, "containers": [{"name": name, **container}], **pod},
            },
        },
    }


def infrastructure(namespace: str, zone: str, mysql: dict[str, str]) -> list[dict[str, Any]]:
    """MySQL, Nacos, and RabbitMQ as single replicas: what upstream's three charts provide, minus HA.

    MySQL keeps its data on a PersistentVolumeClaim (the cluster's default class) so a pod restart
    — the scale-to-zero card — finds the tables the services seeded at their own startup.
    MySQL 5.7 defaults to 151 connections and 25 services open ten each at startup; with 1000 it
    sizes performance_schema to about a gibibyte of anonymous memory before the first query, so
    performance_schema is off. Nacos runs standalone on embedded Derby in a memory-backed emptyDir:
    Derby's first boot creates the database with many small synchronous writes, and on this host's
    saturated disk that exceeds the ten-second login timeout Nacos hard-codes for it; the volume
    also holds JRaft's RocksDB, which preallocates a few hundred mebibytes, so it is sized at 1Gi
    inside a 2Gi pod limit. Nacos's client talks gRPC on 9848 as well as HTTP on 8848, and
    registration is fail-fast, so Nacos must be Ready before any Java pod starts.
    """
    resources = {"requests": {"cpu": "250m", "memory": "512Mi"}, "limits": {"cpu": "1000m", "memory": "1Gi"}}
    return [
        {
            "apiVersion": "v1",
            "kind": "PersistentVolumeClaim",
            "metadata": _metadata(MYSQL_VOLUME, namespace),
            "spec": {"accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": MYSQL_VOLUME_SIZE}}},
        },
        _config_map("nacos", namespace, {"NACOS_ADDRS": "nacos:8848"}),
        _config_map("rabbitmq", namespace, {"rabbitmq_host": "rabbitmq"}),
        _service("mysql", namespace, {"mysql": 3306}),
        _service("nacos", namespace, {"http": 8848, "grpc": 9848}),
        _service("rabbitmq", namespace, {"amqp": 5672}),
        _deployment(
            "mysql",
            namespace,
            zone,
            {
                "image": MYSQL_IMAGE,
                "command": [
                    "sh",
                    "-c",
                    f"ulimit -n {OPEN_FILES_LIMIT} && exec docker-entrypoint.sh mysqld {MYSQL_FLAGS}",
                ],
                "env": _env(
                    {
                        "MYSQL_ROOT_PASSWORD": mysql["password"],
                        "MYSQL_DATABASE": mysql["database"],
                        "MYSQL_USER": mysql["user"],
                        "MYSQL_PASSWORD": mysql["password"],
                    }
                ),
                "ports": [{"containerPort": 3306}],
                "volumeMounts": [{"name": "data", "mountPath": "/var/lib/mysql"}],
                "readinessProbe": {"tcpSocket": {"port": 3306}, "initialDelaySeconds": 20, "periodSeconds": 10},
                "resources": {**resources, "limits": {"cpu": "1000m", "memory": "1536Mi"}},
            },
            volumes=[{"name": "data", "persistentVolumeClaim": {"claimName": MYSQL_VOLUME}}],
        ),
        _deployment(
            "nacos",
            namespace,
            zone,
            {
                "image": NACOS_IMAGE,
                "env": _env(
                    {
                        "MODE": "standalone",
                        "PREFER_HOST_MODE": "hostname",
                        "JVM_XMS": "512m",
                        "JVM_XMX": "512m",
                        "JVM_XMN": "256m",
                    }
                ),
                "ports": [{"containerPort": 8848}, {"containerPort": 9848}],
                "volumeMounts": [{"name": "data", "mountPath": "/home/nacos/data"}],
                "readinessProbe": {
                    "httpGet": {"path": "/nacos/v1/console/health/readiness", "port": 8848},
                    "initialDelaySeconds": 30,
                    "periodSeconds": 10,
                },
                "resources": {**resources, "limits": {"cpu": "2000m", "memory": "2Gi"}},
            },
            volumes=[{"name": "data", "emptyDir": {"medium": "Memory", "sizeLimit": "1Gi"}}],
        ),
        _deployment(
            "rabbitmq",
            namespace,
            zone,
            {
                "image": RABBITMQ_IMAGE,
                "command": ["sh", "-c", f"ulimit -n {OPEN_FILES_LIMIT} && exec docker-entrypoint.sh rabbitmq-server"],
                "env": _env(
                    {
                        "RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS": RABBITMQ_ERL_ARGS,
                        "RABBITMQ_VM_MEMORY_HIGH_WATERMARK": RABBITMQ_WATERMARK,
                    }
                ),
                "ports": [{"containerPort": 5672}],
                "readinessProbe": {"tcpSocket": {"port": 5672}, "initialDelaySeconds": 20, "periodSeconds": 10},
                "resources": {
                    "requests": {"cpu": "100m", "memory": "256Mi"},
                    "limits": {"cpu": "500m", "memory": "1Gi"},
                },
            },
        ),
    ]


def workload(namespace: str, zone: str, locustfile: str) -> list[dict[str, Any]]:
    """Our own Locust against the dashboard, the documented entry point (upstream ships no load)."""
    return [
        _config_map(WORKLOAD_DRIVER, namespace, {"locustfile.py": locustfile}),
        _deployment(
            WORKLOAD_DRIVER,
            namespace,
            zone,
            {
                "image": LOCUST_IMAGE,
                "args": [
                    "--headless",
                    "--locustfile=/mnt/locust/locustfile.py",
                    f"--host=http://{DASHBOARD}:8080",
                    f"--users={LOCUST_USERS}",
                    f"--spawn-rate={LOCUST_SPAWN_RATE}",
                ],
                "volumeMounts": [{"name": "locustfile", "mountPath": "/mnt/locust"}],
                "resources": {
                    "requests": {"cpu": "100m", "memory": "128Mi"},
                    "limits": {"cpu": "500m", "memory": "512Mi"},
                },
            },
            volumes=[{"name": "locustfile", "configMap": {"name": WORKLOAD_DRIVER}}],
        ),
    ]


def _with_registry(resources: list[dict[str, Any]], registry: str) -> list[dict[str, Any]]:
    """Prefix every image with the registry the nodes pull from, when the pin names one."""
    for resource in resources:
        if resource["kind"] != "Deployment":
            continue
        pod = resource["spec"]["template"]["spec"]
        for container in [*pod.get("initContainers", []), *pod["containers"]]:
            container["image"] = f"{registry}/{container['image']}"
    return resources


def render(
    upstream: Upstream,
    profile: dict[str, Any],
    namespace: str,
    locustfile: str,
    mysql: dict[str, str] = MYSQL,
    registry: str = "",
) -> list[dict[str, Any]]:
    """Every resource, in apply order: configuration, infrastructure, Services, Deployments, workload.

    Services precede Deployments because the dashboard's nginx resolves the gateway's name once at
    start; the dashboard itself is rendered last.
    """
    check_invariants(upstream, profile)
    zone = profile["zone"]
    kept = [d for d in upstream.deployments if _name(d) not in ORPHANS]
    kept.sort(key=lambda d: _name(d) == DASHBOARD)
    java = set(profile["services"]) - set(profile["non_java"])
    resources = [
        *(mysql_secret(name, namespace, mysql) for name in secret_names(kept)),
        *infrastructure(namespace, zone, mysql),
        *(transform_service(service, namespace) for service in upstream.services),
        *(transform_deployment(deployment, namespace, zone, _name(deployment) in java) for deployment in kept),
        *workload(namespace, zone, locustfile),
    ]
    return _with_registry(resources, registry) if registry else resources
