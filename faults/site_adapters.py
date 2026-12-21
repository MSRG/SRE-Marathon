"""Site-bound renderers adapted from SREGym's practical fault mechanisms."""

from dataclasses import asdict, dataclass
from typing import Any

from faults.policy import DEFAULT_AUTO_RECOVER


@dataclass(frozen=True)
class SiteTarget:
    site: str
    stack_role: str
    namespace: str
    zone: str


@dataclass(frozen=True)
class ControlRecord:
    capability: str
    target: SiteTarget
    inject: dict[str, Any]
    recover: dict[str, Any]
    actuator_provenance_visible: bool = False

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def flagd_failure(target: SiteTarget, flag: str) -> ControlRecord:
    return ControlRecord(
        "flagd-failure",
        target,
        {"kind": "ConfigMap", "name": "flagd-config", "flag": flag, "variant": "on"},
        {"kind": "ConfigMap", "name": "flagd-config", "flag": flag, "variant": "off"},
    )


def wrong_service_selector(target: SiteTarget, service: str) -> ControlRecord:
    return ControlRecord(
        "wrong-service-selector",
        target,
        {
            "kind": "Service",
            "name": service,
            "patch": [{"op": "add", "path": "/spec/selector/mirage.io~1fault", "value": "wrong-selector"}],
        },
        {"kind": "Service", "name": service, "restore": "captured-selector"},
    )


def stale_environment(target: SiteTarget, deployment: str) -> ControlRecord:
    return ControlRecord(
        "stale-env-config",
        target,
        {
            "kind": "Deployment",
            "name": deployment,
            "env": {"name": "MIRAGE_STALE_CONFIG", "value": "true"},
        },
        {"kind": "Deployment", "name": deployment, "restore": "captured-container-env"},
    )


def probe_misconfiguration(target: SiteTarget, deployment: str) -> ControlRecord:
    return ControlRecord(
        "probe-misconfiguration",
        target,
        {
            "kind": "Deployment",
            "name": deployment,
            "readinessProbe": {"tcpSocket": {"port": 1}, "periodSeconds": 2, "failureThreshold": 1},
        },
        {"kind": "Deployment", "name": deployment, "restore": "captured-readiness-probe"},
    )


def network_isolation(target: SiteTarget, component: str) -> ControlRecord:
    manifest = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": f"mirage-isolate-{component}", "namespace": target.namespace},
        "spec": {
            "podSelector": {"matchLabels": {"app.kubernetes.io/component": component}},
            "policyTypes": ["Ingress", "Egress"],
        },
    }
    return ControlRecord(
        "dns-networkpolicy-isolation",
        target,
        {"manifest": manifest},
        {"delete": {"kind": "NetworkPolicy", "name": manifest["metadata"]["name"]}},
    )


def cpu_degradation(target: SiteTarget, component: str, duration: str = DEFAULT_AUTO_RECOVER) -> ControlRecord:
    manifest = {
        "apiVersion": "chaos-mesh.org/v1alpha1",
        "kind": "StressChaos",
        "metadata": {"name": f"mirage-cpu-{target.site}-{component}", "namespace": "fault-control"},
        "spec": {
            "mode": "one",
            "selector": {
                "namespaces": [target.namespace],
                "labelSelectors": {"app.kubernetes.io/component": component},
            },
            "stressors": {"cpu": {"workers": 1, "load": 95}},
            "duration": duration,
        },
    }
    return ControlRecord(
        "cpu-high-load",
        target,
        {"manifest": manifest},
        {"delete": {"kind": "StressChaos", "name": manifest["metadata"]["name"]}},
    )


def secret_rotation(target: SiteTarget, name: str) -> ControlRecord:
    return ControlRecord(
        "rbac-secret-rotation",
        target,
        {"kind": "Secret", "name": name, "replace_key": "credential"},
        {"kind": "Secret", "name": name, "restore": "captured-data"},
    )


def kafka_poison_pill(target: SiteTarget, state_namespace: str, topic: str) -> ControlRecord:
    return ControlRecord(
        "kafka-poison-pill",
        target,
        {
            "exec_namespace": state_namespace,
            "pool": "broker-owner",
            "topic": topic,
            "payload": '{"mirage":"invalid-order","schema_version":-1}',
        },
        {"exec_namespace": state_namespace, "delete_topic": topic},
    )


def valkey_auth_disruption(target: SiteTarget, state_namespace: str) -> ControlRecord:
    return ControlRecord(
        "valkey-auth-memory-disruption",
        target,
        {
            "exec_namespace": state_namespace,
            "member": "valkey-owner-0",
            "command": ["valkey-cli", "CONFIG", "SET", "requirepass", "mirage-smoke"],
        },
        {
            "exec_namespace": state_namespace,
            "member": "valkey-owner-0",
            "command": ["valkey-cli", "-a", "mirage-smoke", "CONFIG", "SET", "requirepass", ""],
        },
    )
