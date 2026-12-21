"""Render the strict site-local application, state, and routing profile."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

PROFILE_DIR = Path(__file__).resolve().parent
ZONE_KEY = "topology.kubernetes.io/zone"
PART_OF = "opentelemetry-demo"
VALKEY_IMAGE = "valkey/valkey:9.0.1-alpine3.23"
VALKEY_EXPORTER_IMAGE = (
    "ghcr.io/oliver006/redis_exporter@sha256:d4e0a0ad55fa4f968eea4519b518b16dac887debd06c790a6be2f60940538d82"
)
HAPROXY_IMAGE = "haproxy:3.2.4-alpine3.22"
SESSION_MAXLIFE = "5m"
"""How long the router keeps a session on the site it was first given.

After this, the session is rebalanced, so a repaired site can receive traffic again."""
POSTGRES_IMAGE = "ghcr.io/cloudnative-pg/postgresql:17.6"
KAFKA_VERSION = "4.3.0"
KAFKA_METADATA_VERSION = "4.3-IV0"
FAILOVER_CONTROLLER_IMAGE = "python@sha256:efcdfa6a6b2fd2afb9c7dfa9a5b288a6f68338b5cfdebe6b637d986067d85757"
KUBECTL_IMAGE = "registry.k8s.io/kubectl@sha256:d08f476d04d0e30f426f06bc6ff6c38913aaa4591943046b77e2f74a72d3611c"


@dataclass(frozen=True)
class Site:
    id: str
    owner_zone: str
    dr_zone: str
    active_namespace: str
    dr_namespace: str
    state_namespace: str
    listener_port: int


@dataclass(frozen=True)
class SiteInventory:
    routing_namespace: str
    sites: tuple[Site, ...]


def load_inventory(path: Path = PROFILE_DIR / "sites.json") -> SiteInventory:
    """Load the deployment boundary once into immutable site descriptors."""
    raw = json.loads(path.read_text())
    sites = tuple(Site(**item) for item in raw["sites"])
    ids = {site.id for site in sites}
    ports = {site.listener_port for site in sites}
    if len(ids) != len(sites) or len(ports) != len(sites):
        raise ValueError("site IDs and listener ports must be unique")
    if any(site.owner_zone == site.dr_zone for site in sites):
        raise ValueError("owner and DR zones must differ")
    return SiteInventory(routing_namespace=raw["routing_namespace"], sites=sites)


def app_values(site: Site, role: str) -> dict[str, Any]:
    """Return chart overrides that pin one stack and identify every emitted signal."""
    if role not in {"active", "dr"}:
        raise ValueError(f"unknown stack role: {role}")
    zone = site.owner_zone if role == "active" else site.dr_zone
    namespace = site.active_namespace if role == "active" else site.dr_namespace
    return {
        "default": {
            "replicas": 1,
            "schedulingRules": {"nodeSelector": {ZONE_KEY: zone}},
            "envOverrides": [
                {
                    "name": "OTEL_RESOURCE_ATTRIBUTES",
                    "value": (
                        f"mirage.site={site.id},mirage.stack_role={role},"
                        f"mirage.execution_zone={zone},k8s.namespace.name={namespace},"
                        f"k8s.node.label.topology.kubernetes.io/zone={zone}"
                    ),
                }
            ],
        },
        "components": {
            "load-generator": {"enabled": False},
            "accounting": {"enabled": True, "replicas": 1 if role == "active" else 0},
            "fraud-detection": {"enabled": True, "replicas": 1 if role == "active" else 0},
            "kafka": {"enabled": False},
            "postgresql": {"enabled": False},
            "valkey-cart": {"enabled": False},
        },
    }


def namespace_manifest(name: str, site: str | None = None, role: str | None = None) -> dict[str, Any]:
    labels = {"mirage.io/plane": "application"}
    if site:
        labels["mirage.io/site"] = site
    if role:
        labels["mirage.io/stack-role"] = role
    return {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": name, "labels": labels}}


def app_namespace_manifests(site: Site, namespace: str, role: str) -> list[dict[str, Any]]:
    """Render local aliases and a zone-pinned Valkey primary gateway for one app stack."""
    zone = site.owner_zone if role == "active" else site.dr_zone
    labels = {
        "app.kubernetes.io/part-of": PART_OF,
        "mirage.io/site": site.id,
        "mirage.io/stack-role": role,
    }
    aliases = {
        "postgresql": f"postgresql-rw.{site.state_namespace}.svc.cluster.local",
        "kafka": f"kafka-kafka-bootstrap.{site.state_namespace}.svc.cluster.local",
        "otel-collector": "otel-agent-collector.observe-agent.svc.cluster.local",
    }
    resources = [namespace_manifest(namespace, site.id, role)]
    resources.extend(
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {"name": name, "namespace": namespace, "labels": labels},
            "spec": {"type": "ExternalName", "externalName": target},
        }
        for name, target in aliases.items()
    )
    resources.extend(_valkey_gateway(site, namespace, role, zone, labels))
    return resources


def _valkey_gateway(site: Site, namespace: str, role: str, zone: str, labels: dict[str, str]) -> list[dict[str, Any]]:
    owner = f"valkey-owner-0.valkey-owner.{site.state_namespace}.svc.cluster.local"
    dr = f"valkey-dr-0.valkey-dr.{site.state_namespace}.svc.cluster.local"
    config = f"""global
  maxconn 256
  stats socket ipv4@127.0.0.1:9999 level admin
defaults
  mode tcp
  timeout connect 2s
  timeout client 30s
  timeout server 30s
resolvers kubernetes
  nameserver dns kube-dns.kube-system.svc.cluster.local:53
  accepted_payload_size 8192
  hold valid 5s
frontend valkey
  bind :6379
  default_backend primary
frontend health
  mode http
  bind :8404
  http-request return status 200 content-type text/plain string ok if {{ nbsrv(primary) gt 0 }}
  http-request return status 503 content-type text/plain string unavailable
backend primary
  option tcp-check
  tcp-check connect
  tcp-check send-binary 2a310d0a24340d0a524f4c450d0a
  tcp-check expect string master
  server owner {owner}:6379 check inter 2s fall 2 rise 1 resolvers kubernetes init-addr none
  server dr {dr}:6379 check inter 2s fall 2 rise 1 resolvers kubernetes init-addr none
"""
    selector = {"app.kubernetes.io/name": "valkey-gateway", "mirage.io/site": site.id, "mirage.io/stack-role": role}
    return [
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": "valkey-gateway", "namespace": namespace, "labels": labels},
            "data": {"haproxy.cfg": config},
        },
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {"name": "valkey-gateway", "namespace": namespace, "labels": labels},
            "spec": {
                "replicas": 1,
                "selector": {"matchLabels": selector},
                "template": {
                    "metadata": {"labels": selector | labels},
                    "spec": {
                        "nodeSelector": {ZONE_KEY: zone},
                        "containers": [
                            {
                                "name": "haproxy",
                                "image": HAPROXY_IMAGE,
                                "args": ["-f", "/usr/local/etc/haproxy/haproxy.cfg"],
                                "ports": [
                                    {"name": "valkey", "containerPort": 6379},
                                    {"name": "health", "containerPort": 8404},
                                ],
                                "readinessProbe": {
                                    "httpGet": {"path": "/ready", "port": "health"},
                                    "periodSeconds": 3,
                                    "failureThreshold": 3,
                                },
                                "resources": {
                                    "requests": {"cpu": "10m", "memory": "16Mi"},
                                    "limits": {"cpu": "100m", "memory": "64Mi"},
                                },
                                "volumeMounts": [{"name": "config", "mountPath": "/usr/local/etc/haproxy"}],
                            }
                        ],
                        "volumes": [{"name": "config", "configMap": {"name": "valkey-gateway"}}],
                    },
                },
            },
        },
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {"name": "valkey-cart", "namespace": namespace, "labels": labels},
            "spec": {"selector": selector, "ports": [{"name": "valkey", "port": 6379, "targetPort": "valkey"}]},
        },
    ]


def state_manifests(site: Site) -> list[dict[str, Any]]:
    """Render one disjoint PostgreSQL, Valkey, and Kafka replication domain."""
    return [
        namespace_manifest(site.state_namespace, site.id, "state"),
        *_postgres_manifests(site),
        *_valkey_manifests(site),
        *_kafka_manifests(site),
    ]


def _postgres_manifests(site: Site) -> list[dict[str, Any]]:
    labels = {"mirage.io/site": site.id, "app.kubernetes.io/part-of": PART_OF}
    return [
        {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": "postgresql-app", "namespace": site.state_namespace, "labels": labels},
            "type": "kubernetes.io/basic-auth",
            "stringData": {"username": "otelu", "password": "otelp"},
        },
        {
            "apiVersion": "postgresql.cnpg.io/v1",
            "kind": "Cluster",
            "metadata": {"name": "postgresql", "namespace": site.state_namespace, "labels": labels},
            "spec": {
                "instances": 2,
                "imageName": POSTGRES_IMAGE,
                "failoverDelay": 5,
                "primaryUpdateMethod": "switchover",
                "bootstrap": {
                    "initdb": {
                        "database": "otel",
                        "owner": "otelu",
                        "secret": {"name": "postgresql-app"},
                        "postInitApplicationSQLRefs": {
                            "configMapRefs": [{"name": "postgresql-init", "key": "init.sql"}]
                        },
                    }
                },
                "storage": {"storageClass": "standard", "size": "2Gi"},
                "affinity": {
                    "enablePodAntiAffinity": True,
                    "topologyKey": ZONE_KEY,
                    "podAntiAffinityType": "required",
                    "nodeAffinity": {
                        "requiredDuringSchedulingIgnoredDuringExecution": {
                            "nodeSelectorTerms": [
                                {
                                    "matchExpressions": [
                                        {"key": ZONE_KEY, "operator": "In", "values": [site.owner_zone, site.dr_zone]}
                                    ]
                                }
                            ]
                        }
                    },
                },
                "resources": {
                    "requests": {"cpu": "50m", "memory": "128Mi"},
                    "limits": {"cpu": "500m", "memory": "512Mi"},
                },
            },
        },
    ]


def _valkey_manifests(site: Site) -> list[dict[str, Any]]:
    namespace = site.state_namespace
    owner_fqdn = f"valkey-owner-0.valkey-owner.{namespace}.svc.cluster.local"
    dr_fqdn = f"valkey-dr-0.valkey-dr.{namespace}.svc.cluster.local"
    labels = {"mirage.io/site": site.id, "app.kubernetes.io/part-of": PART_OF}
    config = {
        "start.sh": f"""#!/bin/sh
set -eu
member="$1"
master="$(valkey-cli -h valkey-sentinel -p 26379 --raw SENTINEL get-master-addr-by-name {site.id} 2>/dev/null | sed -n '1p' || true)"
if [ -n "$master" ] && [ "$master" != "$HOSTNAME.valkey-$member.{namespace}.svc.cluster.local" ]; then
  exec valkey-server --appendonly yes --appendfsync everysec --replicaof "$master" 6379
fi
if [ "$member" = owner ]; then
  exec valkey-server --appendonly yes --appendfsync everysec
fi
until valkey-cli -h {owner_fqdn} ping >/dev/null 2>&1; do sleep 1; done
exec valkey-server --appendonly yes --appendfsync everysec --replicaof {owner_fqdn} 6379
""",
        "start-sentinel.sh": """#!/bin/sh
set -eu
cp /config/sentinel.conf /tmp/sentinel.conf
exec valkey-sentinel /tmp/sentinel.conf
""",
        "sentinel.conf": f"""port 26379
dir /tmp
sentinel resolve-hostnames yes
sentinel announce-hostnames yes
sentinel monitor {site.id} {owner_fqdn} 6379 2
sentinel down-after-milliseconds {site.id} 5000
sentinel failover-timeout {site.id} 15000
sentinel parallel-syncs {site.id} 1
""",
    }
    resources: list[dict[str, Any]] = [
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": "valkey-ha", "namespace": namespace, "labels": labels},
            "data": config,
        }
    ]
    for member, zone in (("owner", site.owner_zone), ("dr", site.dr_zone)):
        selector = {"app.kubernetes.io/name": f"valkey-{member}", "mirage.io/site": site.id}
        resources.extend(
            [
                {
                    "apiVersion": "v1",
                    "kind": "Service",
                    "metadata": {"name": f"valkey-{member}", "namespace": namespace, "labels": labels},
                    "spec": {
                        "clusterIP": "None",
                        "publishNotReadyAddresses": True,
                        "selector": selector,
                        "ports": [
                            {"name": "valkey", "port": 6379},
                            {"name": "sentinel", "port": 26379},
                            {"name": "metrics", "port": 9121},
                        ],
                    },
                },
                _valkey_statefulset(site, member, zone, selector, labels),
            ]
        )
    witness_selector = {"app.kubernetes.io/name": "valkey-sentinel-witness", "mirage.io/site": site.id}
    resources.extend(
        [
            {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "metadata": {"name": "valkey-sentinel-witness", "namespace": namespace, "labels": labels},
                "spec": {
                    "replicas": 1,
                    "selector": {"matchLabels": witness_selector},
                    "template": {
                        "metadata": {"labels": witness_selector | labels},
                        "spec": {
                            "nodeSelector": {"node-role.kubernetes.io/control-plane": ""},
                            "tolerations": [
                                {
                                    "key": "node-role.kubernetes.io/control-plane",
                                    "operator": "Exists",
                                    "effect": "NoSchedule",
                                }
                            ],
                            "containers": [_sentinel_container()],
                            "volumes": [{"name": "config", "configMap": {"name": "valkey-ha", "defaultMode": 493}}],
                        },
                    },
                },
            },
            {
                "apiVersion": "v1",
                "kind": "Service",
                "metadata": {"name": "valkey-sentinel", "namespace": namespace, "labels": labels},
                "spec": {
                    "selector": {"mirage.io/site": site.id, "mirage.io/valkey-sentinel": "true"},
                    "ports": [{"name": "sentinel", "port": 26379, "targetPort": "sentinel"}],
                },
            },
            {
                "apiVersion": "v1",
                "kind": "Service",
                "metadata": {"name": "valkey-sentinel-witness", "namespace": namespace, "labels": labels},
                "spec": {
                    "selector": witness_selector,
                    "ports": [{"name": "sentinel", "port": 26379, "targetPort": "sentinel"}],
                },
            },
        ]
    )
    assert dr_fqdn
    return resources


def _valkey_statefulset(
    site: Site, member: str, zone: str, selector: dict[str, str], labels: dict[str, str]
) -> dict[str, Any]:
    return {
        "apiVersion": "apps/v1",
        "kind": "StatefulSet",
        "metadata": {"name": f"valkey-{member}", "namespace": site.state_namespace, "labels": labels},
        "spec": {
            "serviceName": f"valkey-{member}",
            "replicas": 1,
            "selector": {"matchLabels": selector},
            "template": {
                "metadata": {
                    "labels": selector | labels | {"mirage.io/valkey-sentinel": "true", "mirage.io/member": member}
                },
                "spec": {
                    "nodeSelector": {ZONE_KEY: zone},
                    "containers": [
                        {
                            "name": "valkey",
                            "image": VALKEY_IMAGE,
                            "command": ["/config/start.sh", member],
                            "ports": [{"name": "valkey", "containerPort": 6379}],
                            "readinessProbe": {"exec": {"command": ["valkey-cli", "ping"]}, "periodSeconds": 3},
                            "resources": {
                                "requests": {"cpu": "25m", "memory": "32Mi"},
                                "limits": {"cpu": "250m", "memory": "128Mi"},
                            },
                            "volumeMounts": [
                                {"name": "config", "mountPath": "/config"},
                                {"name": "data", "mountPath": "/data"},
                            ],
                        },
                        _sentinel_container(),
                        _valkey_exporter_container(),
                    ],
                    "volumes": [{"name": "config", "configMap": {"name": "valkey-ha", "defaultMode": 493}}],
                },
            },
            "volumeClaimTemplates": [
                {
                    "metadata": {"name": "data"},
                    "spec": {
                        "accessModes": ["ReadWriteOnce"],
                        "storageClassName": "standard",
                        "resources": {"requests": {"storage": "1Gi"}},
                    },
                }
            ],
        },
    }


def _valkey_exporter_container() -> dict[str, Any]:
    return {
        "name": "valkey-exporter",
        "image": VALKEY_EXPORTER_IMAGE,
        "env": [{"name": "REDIS_ADDR", "value": "redis://127.0.0.1:6379"}],
        "ports": [{"name": "metrics", "containerPort": 9121}],
        "readinessProbe": {
            "httpGet": {"path": "/metrics", "port": "metrics"},
            "periodSeconds": 5,
        },
        "resources": {
            "requests": {"cpu": "10m", "memory": "16Mi"},
            "limits": {"cpu": "100m", "memory": "64Mi"},
        },
    }


def _sentinel_container() -> dict[str, Any]:
    return {
        "name": "sentinel",
        "image": VALKEY_IMAGE,
        "command": ["/config/start-sentinel.sh"],
        "ports": [{"name": "sentinel", "containerPort": 26379}],
        "readinessProbe": {
            "exec": {"command": ["valkey-cli", "-p", "26379", "ping"]},
            "periodSeconds": 3,
        },
        "resources": {
            "requests": {"cpu": "10m", "memory": "16Mi"},
            "limits": {"cpu": "100m", "memory": "64Mi"},
        },
        "volumeMounts": [{"name": "config", "mountPath": "/config"}],
    }


def _kafka_manifests(site: Site) -> list[dict[str, Any]]:
    namespace = site.state_namespace
    labels = {"strimzi.io/cluster": "kafka", "mirage.io/site": site.id}
    pools = [
        _kafka_pool("controller-owner", "controller", site.owner_zone, namespace, labels),
        _kafka_pool("controller-dr", "controller", site.dr_zone, namespace, labels),
        _kafka_pool("controller-witness", "controller", None, namespace, labels),
        _kafka_pool("broker-owner", "broker", site.owner_zone, namespace, labels),
        _kafka_pool("broker-dr", "broker", site.dr_zone, namespace, labels),
    ]
    return [
        *pools,
        {
            # Strimzi runs Kafka Exporter as a Deployment but publishes no Service for it; the
            # static Prometheus scrape job in envs/telemetry needs a stable in-cluster DNS name.
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {"name": "kafka-kafka-exporter", "namespace": namespace, "labels": labels},
            "spec": {
                "selector": {"strimzi.io/cluster": "kafka", "strimzi.io/name": "kafka-kafka-exporter"},
                "ports": [{"name": "metrics", "port": 9404, "targetPort": "tcp-prometheus"}],
            },
        },
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": "kafka-metrics", "namespace": namespace, "labels": labels},
            "data": {
                "kafka-metrics-config.yml": """lowercaseOutputName: true
rules:
  - pattern: 'kafka.server<type=BrokerTopicMetrics, name=(FailedProduceRequests|TotalProduceRequests|FailedFetchRequests|TotalFetchRequests)PerSec><>Count'
    name: kafka_server_brokertopicmetrics_$1_total
    type: COUNTER
"""
            },
        },
        {
            "apiVersion": "kafka.strimzi.io/v1",
            "kind": "Kafka",
            "metadata": {"name": "kafka", "namespace": namespace, "labels": {"mirage.io/site": site.id}},
            "spec": {
                "kafka": {
                    "version": KAFKA_VERSION,
                    "metadataVersion": KAFKA_METADATA_VERSION,
                    "rack": {"topologyKey": ZONE_KEY},
                    "listeners": [{"name": "plain", "port": 9092, "type": "internal", "tls": False}],
                    "config": {
                        "auto.create.topics.enable": True,
                        # The lab deliberately adds inter-zone latency and often runs on a small,
                        # I/O-contended kind host. Kafka's 1s/2s KRaft defaults can create an
                        # election/fsync feedback loop during safe rolling updates.
                        "controller.quorum.election.backoff.max.ms": 5000,
                        "controller.quorum.election.timeout.ms": 10000,
                        "controller.quorum.fetch.timeout.ms": 15000,
                        "default.replication.factor": 2,
                        "min.insync.replicas": 1,
                        "offsets.topic.replication.factor": 2,
                        "transaction.state.log.replication.factor": 2,
                        "transaction.state.log.min.isr": 1,
                    },
                    "metricsConfig": {
                        "type": "jmxPrometheusExporter",
                        "valueFrom": {
                            "configMapKeyRef": {
                                "name": "kafka-metrics",
                                "key": "kafka-metrics-config.yml",
                            }
                        },
                    },
                },
                "kafkaExporter": {
                    "topicRegex": ".*",
                    "groupRegex": ".*",
                    "showAllOffsets": True,
                    "resources": {
                        "requests": {"cpu": "25m", "memory": "64Mi"},
                        "limits": {"cpu": "250m", "memory": "128Mi"},
                    },
                },
            },
        },
    ]


def _kafka_pool(name: str, role: str, zone: str | None, namespace: str, labels: dict[str, str]) -> dict[str, Any]:
    node_ids = {
        "broker-owner": 0,
        "broker-dr": 1,
        "controller-owner": 2,
        "controller-dr": 3,
        "controller-witness": 4,
    }
    if zone:
        scheduling = {
            "affinity": {
                "nodeAffinity": {
                    "requiredDuringSchedulingIgnoredDuringExecution": {
                        "nodeSelectorTerms": [
                            {"matchExpressions": [{"key": ZONE_KEY, "operator": "In", "values": [zone]}]}
                        ]
                    }
                }
            }
        }
    else:
        scheduling = {
            "tolerations": [
                {"key": "node-role.kubernetes.io/control-plane", "operator": "Exists", "effect": "NoSchedule"}
            ],
            "affinity": {
                "nodeAffinity": {
                    "requiredDuringSchedulingIgnoredDuringExecution": {
                        "nodeSelectorTerms": [
                            {
                                "matchExpressions": [
                                    {
                                        "key": "node-role.kubernetes.io/control-plane",
                                        "operator": "Exists",
                                    }
                                ]
                            }
                        ]
                    }
                }
            },
        }
    broker = role == "broker"
    return {
        "apiVersion": "kafka.strimzi.io/v1",
        "kind": "KafkaNodePool",
        "metadata": {
            "name": name,
            "namespace": namespace,
            "labels": labels,
            "annotations": {"strimzi.io/next-node-ids": f"[{node_ids[name]}]"},
        },
        "spec": {
            "replicas": 1,
            "roles": [role],
            "storage": {
                "type": "persistent-claim",
                "size": "2Gi" if broker else "1Gi",
                "class": "standard",
                "deleteClaim": True,
                "kraftMetadata": "shared",
            },
            "resources": {
                "requests": {"cpu": "100m" if broker else "50m", "memory": "384Mi" if broker else "192Mi"},
                "limits": {"cpu": "750m" if broker else "250m", "memory": "768Mi" if broker else "384Mi"},
            },
            "jvmOptions": {"-Xms": "256m" if broker else "128m", "-Xmx": "256m" if broker else "128m"},
            "template": {"pod": scheduling},
        },
    }


def router_manifests(inventory: SiteInventory) -> list[dict[str, Any]]:
    """Render explicit site listeners with active-first, same-domain DR fallback."""
    namespace = inventory.routing_namespace
    frontends = []
    backends = []
    service_ports = [{"name": "selector", "port": 8080, "targetPort": 8080}]
    for index, site in enumerate(inventory.sites):
        frontend_name = site.id.replace("-", "_")
        frontends.append(
            f"""frontend listener_{frontend_name}
  bind :{site.listener_port}
  http-request set-header X-MIRAGE-SITE {site.id}
  default_backend {frontend_name}
"""
        )
        backends.append(_router_backend(site))
        service_ports.append(
            {
                "name": site.id,
                "port": site.listener_port,
                "targetPort": site.listener_port,
                "nodePort": 30081 + index,
            }
        )
    selectors = "\n".join(
        f"  acl wants_{site.id.replace('-', '_')} req.hdr(X-MIRAGE-SITE) -i {site.id}\n"
        f"  use_backend {site.id.replace('-', '_')} if wants_{site.id.replace('-', '_')}"
        for site in inventory.sites
    )
    defaults = "  default_backend default_sites"
    default_servers = "\n".join(
        f"  server {site.id} frontend-proxy.{site.active_namespace}.svc.cluster.local:8080 "
        f"cookie {site.id.replace('-', '')} check resolvers kubernetes init-addr none"
        for site in inventory.sites
    )
    config = f"""global
  maxconn 512
defaults
  mode http
  timeout connect 2s
  timeout client 30s
  timeout server 30s
  option httpchk
  http-check send meth GET uri / ver HTTP/1.1 hdr Host localhost
resolvers kubernetes
  nameserver dns kube-dns.kube-system.svc.cluster.local:53
  accepted_payload_size 8192
  hold valid 5s
frontend selector
  bind :8080
{selectors}
{defaults}
{"".join(frontends)}
backend default_sites
  balance roundrobin
  cookie MIRAGE_SITE insert indirect nocache maxlife {SESSION_MAXLIFE}
{default_servers}
{"".join(backends)}
"""
    labels = {"app.kubernetes.io/name": "mirage-site-router", "mirage.io/plane": "routing"}
    resources = [
        namespace_manifest(namespace),
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": "mirage-site-router", "namespace": namespace, "labels": labels},
            "data": {"haproxy.cfg": config},
        },
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {"name": "mirage-site-router", "namespace": namespace, "labels": labels},
            "spec": {
                "replicas": 1,
                "selector": {"matchLabels": labels},
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "nodeSelector": {"node-role.kubernetes.io/control-plane": ""},
                        "tolerations": [
                            {
                                "key": "node-role.kubernetes.io/control-plane",
                                "operator": "Exists",
                                "effect": "NoSchedule",
                            }
                        ],
                        "containers": [
                            {
                                "name": "haproxy",
                                "image": HAPROXY_IMAGE,
                                "args": ["-f", "/usr/local/etc/haproxy/haproxy.cfg"],
                                "ports": [{"containerPort": port["port"]} for port in service_ports],
                                "readinessProbe": {"httpGet": {"path": "/", "port": 8080}, "periodSeconds": 3},
                                "resources": {
                                    "requests": {"cpu": "25m", "memory": "32Mi"},
                                    "limits": {"cpu": "250m", "memory": "128Mi"},
                                },
                                "volumeMounts": [{"name": "config", "mountPath": "/usr/local/etc/haproxy"}],
                            }
                        ],
                        "volumes": [{"name": "config", "configMap": {"name": "mirage-site-router"}}],
                    },
                },
            },
        },
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {"name": "mirage-site-router", "namespace": namespace, "labels": labels},
            "spec": {"type": "NodePort", "selector": labels, "ports": service_ports},
        },
        _workload_deployment(namespace),
    ]
    resources.extend(_failover_controller_manifests(inventory))
    return resources


def _router_backend(site: Site) -> str:
    name = site.id.replace("-", "_")
    return f"""backend {name}
  http-response set-header X-MIRAGE-REQUESTED-SITE {site.id}
  http-response set-header X-MIRAGE-SERVED-BY %[srv_name]
  server active frontend-proxy.{site.active_namespace}.svc.cluster.local:8080 check inter 2s fall 2 rise 1 resolvers kubernetes init-addr none
  server dr frontend-proxy.{site.dr_namespace}.svc.cluster.local:8080 check inter 2s fall 2 rise 1 backup resolvers kubernetes init-addr none
"""


def _workload_deployment(namespace: str) -> dict[str, Any]:
    labels = {"app.kubernetes.io/name": "load-generator", "mirage.io/plane": "workload"}
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "load-generator", "namespace": namespace, "labels": labels},
        "spec": {
            "replicas": 1,
            "selector": {"matchLabels": labels},
            "template": {
                "metadata": {"labels": labels},
                "spec": {
                    "nodeSelector": {"node-role.kubernetes.io/control-plane": ""},
                    "tolerations": [
                        {"key": "node-role.kubernetes.io/control-plane", "operator": "Exists", "effect": "NoSchedule"}
                    ],
                    "containers": [
                        {
                            "name": "load-generator",
                            "image": "ghcr.io/open-telemetry/demo:2.2.0-load-generator",
                            "ports": [{"name": "locust", "containerPort": 8089}],
                            "env": [
                                {"name": "OTEL_SERVICE_NAME", "value": "load-generator"},
                                {
                                    "name": "OTEL_EXPORTER_OTLP_ENDPOINT",
                                    "value": "http://otel-agent-collector.observe-agent.svc.cluster.local:4317",
                                },
                                {"name": "LOCUST_WEB_HOST", "value": "0.0.0.0"},
                                {"name": "LOCUST_WEB_PORT", "value": "8089"},
                                {"name": "LOCUST_USERS", "value": "10"},
                                {"name": "LOCUST_SPAWN_RATE", "value": "1"},
                                {"name": "LOCUST_HOST", "value": "http://mirage-site-router:8080"},
                                {"name": "LOCUST_HEADLESS", "value": "false"},
                                {"name": "LOCUST_AUTOSTART", "value": "true"},
                                {"name": "LOCUST_BROWSER_TRAFFIC_ENABLED", "value": "false"},
                            ],
                            "resources": {
                                "requests": {"cpu": "100m", "memory": "256Mi"},
                                "limits": {"cpu": "1", "memory": "1Gi"},
                            },
                        }
                    ],
                },
            },
        },
    }


def _failover_controller_manifests(inventory: SiteInventory) -> list[dict[str, Any]]:
    namespace = inventory.routing_namespace
    service_account = "site-failover-controller"
    labels = {"app.kubernetes.io/name": "site-failover-controller", "mirage.io/plane": "routing"}
    resources: list[dict[str, Any]] = [
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": {"name": service_account, "namespace": namespace, "labels": labels},
        },
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": "site-failover-controller", "namespace": namespace, "labels": labels},
            "data": {"controller.py": _FAILOVER_CONTROLLER},
        },
    ]
    for site in inventory.sites:
        for app_namespace in (site.active_namespace, site.dr_namespace):
            resources.extend(
                [
                    {
                        "apiVersion": "rbac.authorization.k8s.io/v1",
                        "kind": "Role",
                        "metadata": {"name": service_account, "namespace": app_namespace, "labels": labels},
                        "rules": [
                            {
                                "apiGroups": ["apps"],
                                "resources": ["deployments", "deployments/scale"],
                                "verbs": ["get", "list", "patch"],
                            }
                        ],
                    },
                    {
                        "apiVersion": "rbac.authorization.k8s.io/v1",
                        "kind": "RoleBinding",
                        "metadata": {"name": service_account, "namespace": app_namespace, "labels": labels},
                        "roleRef": {
                            "apiGroup": "rbac.authorization.k8s.io",
                            "kind": "Role",
                            "name": service_account,
                        },
                        "subjects": [{"kind": "ServiceAccount", "name": service_account, "namespace": namespace}],
                    },
                ]
            )
        resources.extend(
            [
                {
                    "apiVersion": "rbac.authorization.k8s.io/v1",
                    "kind": "Role",
                    "metadata": {"name": service_account, "namespace": site.state_namespace, "labels": labels},
                    "rules": [
                        {
                            "apiGroups": ["batch"],
                            "resources": ["jobs"],
                            "verbs": ["create"],
                        }
                    ],
                },
                {
                    "apiVersion": "rbac.authorization.k8s.io/v1",
                    "kind": "RoleBinding",
                    "metadata": {"name": service_account, "namespace": site.state_namespace, "labels": labels},
                    "roleRef": {
                        "apiGroup": "rbac.authorization.k8s.io",
                        "kind": "Role",
                        "name": service_account,
                    },
                    "subjects": [{"kind": "ServiceAccount", "name": service_account, "namespace": namespace}],
                },
            ]
        )
        controller_labels = labels | {"mirage.io/site": site.id}
        resources.append(
            {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "metadata": {
                    "name": f"site-failover-{site.id}",
                    "namespace": namespace,
                    "labels": controller_labels,
                },
                "spec": {
                    "replicas": 1,
                    "selector": {"matchLabels": controller_labels},
                    "template": {
                        "metadata": {"labels": controller_labels},
                        "spec": {
                            "serviceAccountName": service_account,
                            "nodeSelector": {"node-role.kubernetes.io/control-plane": ""},
                            "tolerations": [
                                {
                                    "key": "node-role.kubernetes.io/control-plane",
                                    "operator": "Exists",
                                    "effect": "NoSchedule",
                                }
                            ],
                            "containers": [
                                {
                                    "name": "controller",
                                    "image": FAILOVER_CONTROLLER_IMAGE,
                                    "command": ["python"],
                                    "args": [
                                        "/controller/controller.py",
                                        site.id,
                                        site.active_namespace,
                                        site.dr_namespace,
                                        site.state_namespace,
                                    ],
                                    "resources": {
                                        "requests": {"cpu": "10m", "memory": "24Mi"},
                                        "limits": {"cpu": "100m", "memory": "64Mi"},
                                    },
                                    "volumeMounts": [{"name": "code", "mountPath": "/controller"}],
                                }
                            ],
                            "volumes": [{"name": "code", "configMap": {"name": "site-failover-controller"}}],
                        },
                    },
                },
            }
        )
    return resources


_FAILOVER_CONTROLLER = """import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request

SITE, ACTIVE_NAMESPACE, DR_NAMESPACE, STATE_NAMESPACE = sys.argv[1:]
API = "https://kubernetes.default.svc"
TOKEN = open("/var/run/secrets/kubernetes.io/serviceaccount/token").read()
CONTEXT = ssl.create_default_context(cafile="/var/run/secrets/kubernetes.io/serviceaccount/ca.crt")
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
CONSUMERS = {"accounting", "fraud-detection"}


def request(path, method="GET", body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = HEADERS | {
        "Content-Type": "application/merge-patch+json" if method == "PATCH" else "application/json"
    }
    req = urllib.request.Request(f"{API}{path}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, context=CONTEXT, timeout=5) as response:
        return json.load(response)


def deployments(namespace):
    path = f"/apis/apps/v1/namespaces/{namespace}/deployments?labelSelector=app.kubernetes.io/part-of%3Dopentelemetry-demo"
    return [item["metadata"]["name"] for item in request(path)["items"]]


def scale(namespace, name, replicas):
    path = f"/apis/apps/v1/namespaces/{namespace}/deployments/{name}/scale"
    request(path, "PATCH", {"spec": {"replicas": replicas}})


def promote_valkey_dr():
    dr = f"valkey-dr-0.valkey-dr.{STATE_NAMESPACE}.svc.cluster.local"
    witness = f"valkey-sentinel-witness.{STATE_NAMESPACE}.svc.cluster.local"
    script = f'''set -eu
for sentinel in {dr} {witness}; do
  valkey-cli -h "$sentinel" -p 26379 SENTINEL REMOVE {SITE} || true
done
valkey-cli -h {dr} REPLICAOF NO ONE
for sentinel in {dr} {witness}; do
  valkey-cli -h "$sentinel" -p 26379 SENTINEL MONITOR {SITE} {dr} 6379 2
  valkey-cli -h "$sentinel" -p 26379 SENTINEL SET {SITE} down-after-milliseconds 5000 failover-timeout 15000 parallel-syncs 1
done
'''
    name = f"valkey-dr-promote-{int(time.time())}"
    body = {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": name, "namespace": STATE_NAMESPACE, "labels": {"mirage.io/site": SITE}},
        "spec": {
            "activeDeadlineSeconds": 60,
            "backoffLimit": 2,
            "ttlSecondsAfterFinished": 300,
            "template": {
                "spec": {
                    "restartPolicy": "Never",
                    "containers": [{
                        "name": "promote",
                        "image": "valkey/valkey:9.0.1-alpine3.23",
                        "command": ["sh", "-c", script],
                    }],
                }
            },
        },
    }
    request(f"/apis/batch/v1/namespaces/{STATE_NAMESPACE}/jobs", "POST", body)


def active_healthy():
    url = f"http://frontend-proxy.{ACTIVE_NAMESPACE}.svc.cluster.local:8080/"
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            return response.status == 200
    except (OSError, urllib.error.URLError):
        return False


failures = 0
failed_over = False
while True:
    healthy = active_healthy()
    failures = 0 if healthy else failures + 1
    if healthy and failed_over:
        failed_over = False
        print(f"{SITE}: owner healthy after controlled failback; controller rearmed", flush=True)
    if failures >= 18 and not failed_over:
        for deployment in deployments(ACTIVE_NAMESPACE):
            scale(ACTIVE_NAMESPACE, deployment, 0)
        promote_valkey_dr()
        for deployment in deployments(DR_NAMESPACE):
            if deployment in CONSUMERS:
                scale(DR_NAMESPACE, deployment, 1)
        failed_over = True
        print(f"{SITE}: owner unavailable; active fenced and DR consumers enabled", flush=True)
    time.sleep(5)
"""


def postgres_failback_manifests(site: Site, primary: str) -> list[dict[str, Any]]:
    """Render the pinned in-cluster action that fences a peer-zone PostgreSQL primary."""
    name = "postgres-owner-failback"
    labels = {"mirage.io/site": site.id, "mirage.io/operation": "postgres-failback"}
    return [
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": {"name": name, "namespace": site.state_namespace, "labels": labels},
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "Role",
            "metadata": {"name": name, "namespace": site.state_namespace, "labels": labels},
            "rules": [{"apiGroups": [""], "resources": ["pods"], "verbs": ["get", "delete"]}],
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "RoleBinding",
            "metadata": {"name": name, "namespace": site.state_namespace, "labels": labels},
            "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": name},
            "subjects": [{"kind": "ServiceAccount", "name": name, "namespace": site.state_namespace}],
        },
        {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {"name": name, "namespace": site.state_namespace, "labels": labels},
            "spec": {
                "backoffLimit": 1,
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "restartPolicy": "Never",
                        "serviceAccountName": name,
                        "containers": [
                            {
                                "name": "kubectl",
                                "image": KUBECTL_IMAGE,
                                "args": [
                                    "delete",
                                    "pod",
                                    primary,
                                    "--namespace",
                                    site.state_namespace,
                                    "--wait=false",
                                ],
                                "resources": {
                                    "requests": {"cpu": "10m", "memory": "32Mi"},
                                    "limits": {"cpu": "100m", "memory": "64Mi"},
                                },
                            }
                        ],
                    },
                },
            },
        },
    ]


def dump_manifests(resources: list[dict[str, Any]]) -> str:
    """Serialize rendered resources for kubectl's stdin boundary."""
    return yaml.safe_dump_all(resources, sort_keys=False)
