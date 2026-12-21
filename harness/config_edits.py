"""Validate and apply supported Kubernetes configuration edits."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol

from faults.kube_conflict import retry_write
from harness.errors import HarnessError

logger = logging.getLogger("marathon.harness.config_edits")

KUBECTL_TIMEOUT_ARGS = ("--request-timeout", "60s")

PROBE_HANDLERS = ("http_get", "tcp_socket", "grpc")

DNS_POLICIES = ("ClusterFirst", "ClusterFirstWithHostNet", "Default", "None")

TRAFFIC_POLICIES = ("Cluster", "Local")

MAX_VALUE_CHARS = 100_000
"""How long a ConfigMap value may be."""


class ConfigEditError(HarnessError):
    """A typed configuration mutation could not be read, computed, or written."""


@dataclass(frozen=True)
class Probe:
    """A container probe as the tool accepts it: exactly one handler, plus the timings."""

    handler: str
    port: int
    path: str = "/"
    service: str = ""
    initial_delay_seconds: int = 0
    period_seconds: int = 10
    timeout_seconds: int = 1
    failure_threshold: int = 3

    def manifest(self) -> dict:
        handlers = {
            "http_get": {"httpGet": {"path": self.path, "port": self.port}},
            "tcp_socket": {"tcpSocket": {"port": self.port}},
            "grpc": {"grpc": {"port": self.port, **({"service": self.service} if self.service else {})}},
        }
        return {
            **handlers[self.handler],
            "initialDelaySeconds": self.initial_delay_seconds,
            "periodSeconds": self.period_seconds,
            "timeoutSeconds": self.timeout_seconds,
            "failureThreshold": self.failure_threshold,
        }


@dataclass(frozen=True)
class EnvVarEdit:
    """Set one container environment variable, adding it when the container does not define it."""

    name: str
    variable: str
    value: str
    kind: str = "env_var"


@dataclass(frozen=True)
class ProbeEdit:
    """Replace one container probe whole."""

    name: str
    field: str
    probe: Probe
    kind: str = "readiness_probe"


@dataclass(frozen=True)
class ResourcesEdit:
    """Set any of the four container resource quantities, leaving the ones not named alone."""

    name: str
    cpu_request: str | None = None
    memory_request: str | None = None
    cpu_limit: str | None = None
    memory_limit: str | None = None
    kind: str = "resources"


@dataclass(frozen=True)
class ContainerPortEdit:
    """Rewrite the container's first port entry."""

    name: str
    container_port: int
    host_port: int | None = None
    kind: str = "container_port"


@dataclass(frozen=True)
class DnsPolicyEdit:
    """Set the pod spec's DNS policy, clearing any custom `dnsConfig` unless the policy is None."""

    name: str
    policy: str
    kind: str = "dns_policy"


@dataclass(frozen=True)
class ServiceSelectorEdit:
    """Replace a Service's selector whole, which is what removes a label a fault added."""

    name: str
    selector: Mapping[str, str]
    kind: str = "service_selector"


@dataclass(frozen=True)
class ServiceTargetPortEdit:
    """Point one of a Service's ports at a container port."""

    name: str
    target_port: int | str
    port: int | None = None
    kind: str = "service_target_port"


@dataclass(frozen=True)
class ServicePortEdit:
    """Change the published port while preserving the rest of the port entry."""

    name: str
    new_port: int
    port_name: str | None = None
    kind: str = "service_port"


@dataclass(frozen=True)
class ServiceTrafficPolicyEdit:
    """Set a Service's `internalTrafficPolicy`."""

    name: str
    internal_traffic_policy: str
    kind: str = "service_traffic_policy"


@dataclass(frozen=True)
class ConfigMapKeyEdit:
    """Set one key of one ConfigMap's data, adding it when the ConfigMap does not carry it."""

    name: str
    key: str
    value: str
    kind: str = "configmap_key"


ConfigEdit = (
    EnvVarEdit
    | ProbeEdit
    | ResourcesEdit
    | ContainerPortEdit
    | DnsPolicyEdit
    | ServiceSelectorEdit
    | ServiceTargetPortEdit
    | ServicePortEdit
    | ServiceTrafficPolicyEdit
    | ConfigMapKeyEdit
)

DEPLOYMENT_KINDS = ("env_var", "readiness_probe", "liveness_probe", "resources", "container_port", "dns_policy")
SERVICE_KINDS = ("service_selector", "service_target_port", "service_port", "service_traffic_policy")
CONFIG_KINDS = (*DEPLOYMENT_KINDS, *SERVICE_KINDS, "configmap_key")
"""Every mutation kind `update_config` accepts, in the order the published schema lists them."""


class ConfigEdits(Protocol):
    """What the tool plane needs of a configuration editor: what a call touches, and doing it."""

    def targets(self, edit: ConfigEdit) -> tuple[str, ...]: ...

    def apply(self, edit: ConfigEdit) -> dict: ...


def parse(raw: dict) -> ConfigEdit:
    """One typed edit from the call's arguments, or ``ValueError`` naming what is wrong."""
    kind = _one_of(raw.get("kind"), CONFIG_KINDS, "kind")
    name = _required_name(raw)
    if kind == "env_var":
        return EnvVarEdit(name=name, variable=_required(raw, "variable"), value=str(raw.get("value", "")))
    if kind in ("readiness_probe", "liveness_probe"):
        field = "readinessProbe" if kind == "readiness_probe" else "livenessProbe"
        return ProbeEdit(name=name, field=field, probe=_probe(raw.get("probe")), kind=kind)
    if kind == "resources":
        quantities = {
            key: _quantity(raw.get(key), key) for key in ("cpu_request", "memory_request", "cpu_limit", "memory_limit")
        }
        if not any(quantities.values()):
            raise ValueError("resources needs at least one of cpu_request, memory_request, cpu_limit, memory_limit")
        return ResourcesEdit(name=name, **quantities)
    if kind == "container_port":
        return ContainerPortEdit(
            name=name,
            container_port=_port(raw.get("container_port"), "container_port"),
            host_port=_port(raw["host_port"], "host_port") if raw.get("host_port") is not None else None,
        )
    if kind == "dns_policy":
        return DnsPolicyEdit(name=name, policy=_one_of(raw.get("policy"), DNS_POLICIES, "policy"))
    if kind == "service_selector":
        return ServiceSelectorEdit(name=name, selector=_labels(raw.get("selector")))
    if kind == "service_target_port":
        return ServiceTargetPortEdit(
            name=name,
            target_port=(
                _port_name(raw["target_port"], "target_port")
                if isinstance(raw.get("target_port"), str)
                else _port(raw.get("target_port"), "target_port")
            ),
            port=_port(raw["port"], "port") if raw.get("port") is not None else None,
        )
    if kind == "service_port":
        return ServicePortEdit(
            name=name,
            new_port=_port(raw.get("new_port"), "new_port"),
            port_name=_required(raw, "port_name") if raw.get("port_name") is not None else None,
        )
    if kind == "service_traffic_policy":
        return ServiceTrafficPolicyEdit(
            name=name,
            internal_traffic_policy=_one_of(raw.get("internal_traffic_policy"), TRAFFIC_POLICIES, "policy"),
        )
    value = str(raw.get("value", ""))
    if len(value) > MAX_VALUE_CHARS:
        raise ValueError(f"value must be at most {MAX_VALUE_CHARS} characters")
    return ConfigMapKeyEdit(name=name, key=_required(raw, "key"), value=value)


@dataclass(frozen=True)
class ConfigEditor:
    """Typed configuration mutations against one namespace, through one kubectl seam."""

    namespace: str
    kubectl: Callable[[tuple[str, ...]], str]

    def targets(self, edit: ConfigEdit) -> tuple[str, ...]:
        """Every workload the edit reaches, as bare service names."""
        if edit.kind != "configmap_key":
            return (edit.name,)
        return tuple(sorted(self._mounting_deployments(edit.name)))

    def apply(self, edit: ConfigEdit) -> dict:
        """Write one typed mutation, and return what it changed and which pods it will replace."""
        object_kind = _object_kind(edit.kind)
        describe = f"{self.namespace}/{object_kind}/{edit.name}"

        def once() -> str:
            patch_type, body = self._patch(edit)
            return self.kubectl(
                (
                    "patch",
                    f"{object_kind}/{edit.name}",
                    "--namespace",
                    self.namespace,
                    "--type",
                    patch_type,
                    "--patch",
                    json.dumps(body),
                    *KUBECTL_TIMEOUT_ARGS,
                )
            )

        logger.info("update_config %s on %s", edit.kind, describe)
        stdout = retry_write(once, describe=describe)
        rolled = self._roll_consumers(edit) if edit.kind == "configmap_key" else self._rolled(edit)
        return {"kind": edit.kind, "target": edit.name, "rolled": rolled, "stdout": stdout}

    def _rolled(self, edit: ConfigEdit) -> tuple[str, ...]:
        return (edit.name,) if edit.kind in DEPLOYMENT_KINDS else ()

    def _roll_consumers(self, edit: ConfigEdit) -> tuple[str, ...]:
        restarted = []
        for deployment in self.targets(edit):
            self.kubectl(
                ("rollout", "restart", f"deployment/{deployment}", "--namespace", self.namespace, *KUBECTL_TIMEOUT_ARGS)
            )
            restarted.append(deployment)
        return tuple(restarted)

    def _patch(self, edit: ConfigEdit) -> tuple[str, object]:
        """The one patch this edit writes, plus the patch type kubectl should send it as."""
        if isinstance(edit, EnvVarEdit):
            # A strategic merge patch merges the env list by each entry's `name`, so this sets the variable when it exists and appends it when it does not, without touching the rest.
            container = {"name": self._container_name(edit.name), "env": [{"name": edit.variable, "value": edit.value}]}
            return "strategic", {"spec": {"template": {"spec": {"containers": [container]}}}}
        if isinstance(edit, ProbeEdit):
            index = self._container_index(edit.name)
            return "json", [
                {
                    "op": "replace",
                    "path": f"/spec/template/spec/containers/{index}/{edit.field}",
                    "value": edit.probe.manifest(),
                }
            ]
        if isinstance(edit, ResourcesEdit):
            resources: dict[str, dict[str, str]] = {}
            for field, section, key in (
                ("cpu_request", "requests", "cpu"),
                ("memory_request", "requests", "memory"),
                ("cpu_limit", "limits", "cpu"),
                ("memory_limit", "limits", "memory"),
            ):
                value = getattr(edit, field)
                if value is not None:
                    resources.setdefault(section, {})[key] = value
            container = {"name": self._container_name(edit.name), "resources": resources}
            return "strategic", {"spec": {"template": {"spec": {"containers": [container]}}}}
        if isinstance(edit, ContainerPortEdit):
            index = self._container_index(edit.name)
            port = {"containerPort": edit.container_port}
            if edit.host_port is not None:
                port["hostPort"] = edit.host_port
            # The ports list is replaced rather than merged, because merging cannot remove the `hostPort` a fault added: strategic merge keys ports by `containerPort` and unions their fields.
            return "json", [{"op": "replace", "path": f"/spec/template/spec/containers/{index}/ports", "value": [port]}]
        if isinstance(edit, DnsPolicyEdit):
            spec: dict[str, object] = {"dnsPolicy": edit.policy}
            if edit.policy != "None":
                # A `dnsConfig` left behind by a `dnsPolicy: None` fault is invalid under any other policy's defaults and keeps the pod pointed at the fault's own nameserver.
                spec["dnsConfig"] = None
            return "merge", {"spec": {"template": {"spec": spec}}}
        if isinstance(edit, ServiceSelectorEdit):
            return "json", [{"op": "replace", "path": "/spec/selector", "value": dict(edit.selector)}]
        if isinstance(edit, ServiceTargetPortEdit):
            index = self._service_port_index(edit.name, edit.port)
            return "json", [{"op": "replace", "path": f"/spec/ports/{index}/targetPort", "value": edit.target_port}]
        if isinstance(edit, ServicePortEdit):
            service = self._read("service", edit.name)
            ports = service["spec"].get("ports", [])
            selected = [entry for entry in ports if edit.port_name is None or entry.get("name") == edit.port_name]
            if len(selected) != 1:
                raise ConfigEditError("select exactly one Service port by port_name")
            selected[0]["port"] = edit.new_port
            return "merge", {
                "metadata": {"resourceVersion": service["metadata"]["resourceVersion"]},
                "spec": {"ports": ports},
            }
        if isinstance(edit, ServiceTrafficPolicyEdit):
            return "merge", {"spec": {"internalTrafficPolicy": edit.internal_traffic_policy}}
        return "merge", {"data": {edit.key: edit.value}}

    def _read(self, object_kind: str, name: str) -> dict:
        try:
            return json.loads(
                self.kubectl(
                    (
                        "get",
                        f"{object_kind}/{name}",
                        "--namespace",
                        self.namespace,
                        "--output",
                        "json",
                        *KUBECTL_TIMEOUT_ARGS,
                    )
                )
            )
        except json.JSONDecodeError as exc:
            raise ConfigEditError(f"cannot read {object_kind}/{name} in {self.namespace}: {exc}") from exc

    def _containers(self, name: str) -> list[dict]:
        pod_spec = self._read("deployment", name).get("spec", {}).get("template", {}).get("spec", {})
        containers = pod_spec.get("containers") or []
        if not containers:
            raise ConfigEditError(f"deployment {name!r} has no containers")
        return containers

    def _container_index(self, name: str) -> int:
        """Which container the edit writes: the one named after the Deployment, else the first."""
        containers = self._containers(name)
        return next((index for index, one in enumerate(containers) if one.get("name") == name), 0)

    def _container_name(self, name: str) -> str:
        containers = self._containers(name)
        return str(containers[self._container_index(name)].get("name", name))

    def _service_port_index(self, name: str, port: int | None) -> int:
        ports = self._read("service", name).get("spec", {}).get("ports") or []
        if not ports:
            raise ConfigEditError(f"service {name!r} declares no ports")
        if port is None:
            return 0
        index = next((i for i, one in enumerate(ports) if one.get("port") == port), None)
        if index is None:
            raise ConfigEditError(f"service {name!r} has no port {port}")
        return index

    def _mounting_deployments(self, configmap: str) -> set[str]:
        payload = json.loads(
            self.kubectl(
                ("get", "deployments", "--namespace", self.namespace, "--output", "json", *KUBECTL_TIMEOUT_ARGS)
            )
        )
        return {
            item["metadata"]["name"]
            for item in payload.get("items") or []
            if _mounts(item.get("spec", {}).get("template", {}).get("spec", {}) or {}, configmap)
        }


def _object_kind(kind: str) -> str:
    """Which Kubernetes object one mutation kind writes."""
    if kind == "configmap_key":
        return "configmap"
    return "service" if kind in SERVICE_KINDS else "deployment"


def _mounts(pod_spec: dict, configmap: str) -> bool:
    """Whether one pod spec reads ``configmap``, by any of the three ways a pod can."""
    for volume in pod_spec.get("volumes") or []:
        if (volume.get("configMap") or {}).get("name") == configmap:
            return True
    for container in (pod_spec.get("containers") or []) + (pod_spec.get("initContainers") or []):
        for source in container.get("envFrom") or []:
            if (source.get("configMapRef") or {}).get("name") == configmap:
                return True
        for variable in container.get("env") or []:
            if ((variable.get("valueFrom") or {}).get("configMapKeyRef") or {}).get("name") == configmap:
                return True
    return False


def _required_name(raw: dict) -> str:
    name = str(raw.get("name", "")).strip()
    if not name or "/" in name:
        raise ValueError("name must be the bare name of one object in this episode's namespace")
    return name


def _required(raw: dict, field: str) -> str:
    value = str(raw.get(field, "")).strip()
    if not value:
        raise ValueError(f"{field} is required")
    return value


def _one_of(value: object, allowed: tuple[str, ...], field: str) -> str:
    if value not in allowed:
        raise ValueError(f"{field} must be one of {', '.join(allowed)}, not {value!r}")
    return str(value)


def _port(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535:
        raise ValueError(f"{field} must be a port number between 1 and 65535")
    return value


def _port_name(value: object, field: str) -> str:
    if (
        not isinstance(value, str)
        or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,13}[a-z0-9])?", value)
        or not re.search(r"[a-z]", value)
        or "--" in value
    ):
        raise ValueError(f"{field} must be a Kubernetes named port")
    return value


def _quantity(value: object, field: str) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        raise ValueError(f"{field} must be a Kubernetes quantity such as 256Mi or 500m")
    return text


def _labels(value: object) -> dict[str, str]:
    if not isinstance(value, dict) or not value:
        raise ValueError("selector must be a non-empty object of label names to values")
    return {str(key): str(item) for key, item in value.items()}


def _probe(value: object) -> Probe:
    if not isinstance(value, dict):
        raise ValueError("probe must be an object naming a handler and a port")
    return Probe(
        handler=_one_of(value.get("handler"), PROBE_HANDLERS, "probe.handler"),
        port=_port(value.get("port"), "probe.port"),
        path=str(value.get("path", "/")),
        service=str(value.get("service", "")),
        initial_delay_seconds=_seconds(value, "initial_delay_seconds", 0),
        period_seconds=_seconds(value, "period_seconds", 10),
        timeout_seconds=_seconds(value, "timeout_seconds", 1),
        failure_threshold=_seconds(value, "failure_threshold", 3),
    )


def _seconds(raw: dict, field: str, default: int) -> int:
    value = raw.get(field, default)
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 3600:
        raise ValueError(f"probe.{field} must be a whole number of seconds between 0 and 3600")
    return value
