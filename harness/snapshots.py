"""Capture system state for repair claims and episode completion."""

import hashlib
import json
import logging
import os
import subprocess
import time
from dataclasses import dataclass

from faults.kube_conflict import is_transient
from harness.errors import EpisodeError
from harness.flags import FLAGD_CONFIGMAP, FeatureFlags
from scoring.records import ConfigState

logger = logging.getLogger("marathon.harness.snapshots")

TIMEOUT_S = 60.0

MAX_VALUE_CHARS = 2_048
"""Longer than this and only the digest is recorded."""


def image_digests(namespace: str, services: tuple[str, ...]) -> dict[str, str]:
    """Deployment name to the image it currently runs, for the services in the cone."""
    _budget.spent = False
    try:
        output = subprocess.run(
            ["kubectl", "get", "deployments", "--namespace", namespace, "--output", "json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=TIMEOUT_S,
            check=True,
        ).stdout
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        logger.warning("could not read deployments in %s: %s", namespace, exc)
        return {}

    wanted = set(services)
    digests = {}
    for item in json.loads(output).get("items", []):
        name = item["metadata"]["name"]
        if name not in wanted:
            continue
        containers = item["spec"]["template"]["spec"]["containers"]
        if containers:
            digests[name] = containers[0]["image"]
    return digests


def config_state(namespace: str, watched: tuple[str, ...]) -> tuple[ConfigState, ...]:
    """The configuration fields the artifact oracle decides a config predicate against."""
    _budget.spent = False
    flags = FeatureFlags(namespace=namespace, kubectl=_kubectl).variants()
    entries = [_entry(FLAGD_CONFIGMAP, f"flags.{flag}.defaultVariant", variant) for flag, variant in flags.items()]
    mounted: set[str] = set()
    for name in sorted(set(watched)):
        entries += _workload_state(namespace, name, mounted)
    for configmap in sorted(mounted - {FLAGD_CONFIGMAP}):
        entries += _configmap_state(namespace, configmap)
    return tuple(entries)


def _configmap_state(namespace: str, name: str) -> list[ConfigState]:
    """One ConfigMap's data keys."""
    configmap = _read(namespace, "configmap", name)
    if configmap is None:
        return []
    return [_entry(name, key, value) for key, value in sorted((configmap.get("data") or {}).items())]


def _workload_state(namespace: str, name: str, mounted: set[str]) -> list[ConfigState]:
    """One workload's typed configuration, as far as it can be read."""
    entries: list[ConfigState] = []
    deployment = _read(namespace, "deployment", name)
    if deployment is not None:
        entries += _container_state(name, _workload_container(deployment, name))
        pod_spec = deployment.get("spec", {}).get("template", {}).get("spec", {})
        entries.append(_entry(f"deployment/{name}", "dnsPolicy", pod_spec.get("dnsPolicy")))
        mounted |= _mounted_configmaps(pod_spec)
    service = _read(namespace, "service", name)
    if service is not None:
        spec = service.get("spec", {})
        first = (spec.get("ports") or [{}])[0]
        entries += [
            _entry(f"service/{name}", "ports.0.port", first.get("port")),
            _entry(f"service/{name}", "ports.0.targetPort", first.get("targetPort")),
            _entry(f"service/{name}", "internalTrafficPolicy", spec.get("internalTrafficPolicy")),
            _entry(f"service/{name}", "selector", _canonical(spec.get("selector"))),
        ]
    return entries


def _container_state(name: str, container: dict) -> list[ConfigState]:
    object_name = f"deployment/{name}"
    resources = container.get("resources") or {}
    first_port = (container.get("ports") or [{}])[0]
    entries = [
        _entry(object_name, "ports.0.containerPort", first_port.get("containerPort")),
        _entry(object_name, "ports.0.hostPort", first_port.get("hostPort")),
    ]
    for field in ("readinessProbe", "livenessProbe"):
        probe = container.get(field) or {}
        entries += [
            _entry(object_name, f"{field}.tcpSocket.port", (probe.get("tcpSocket") or {}).get("port")),
            _entry(object_name, f"{field}.httpGet.port", (probe.get("httpGet") or {}).get("port")),
            _entry(object_name, f"{field}.httpGet.path", (probe.get("httpGet") or {}).get("path")),
        ]
    for section in ("requests", "limits"):
        for quantity in ("cpu", "memory"):
            entries.append(
                _entry(object_name, f"resources.{section}.{quantity}", (resources.get(section) or {}).get(quantity))
            )
    for variable in container.get("env") or []:
        # The last definition of a name is the one the container runs with, which is what a shadowing fault relies on.
        if "value" in variable:
            entries.append(_entry(object_name, f"env.{variable['name']}", variable["value"]))
    return entries


def _mounted_configmaps(pod_spec: dict) -> set[str]:
    """Every ConfigMap this pod reads, by any of the three ways a pod can read one."""
    names = {(volume.get("configMap") or {}).get("name") for volume in pod_spec.get("volumes") or []}
    for container in (pod_spec.get("containers") or []) + (pod_spec.get("initContainers") or []):
        names |= {(source.get("configMapRef") or {}).get("name") for source in container.get("envFrom") or []}
        names |= {
            ((variable.get("valueFrom") or {}).get("configMapKeyRef") or {}).get("name")
            for variable in container.get("env") or []
        }
    return {name for name in names if isinstance(name, str)}


def _workload_container(deployment: dict, name: str) -> dict:
    """The container the fault actuators write, so the snapshot reads the same one they wrote."""
    containers = deployment.get("spec", {}).get("template", {}).get("spec", {}).get("containers") or [{}]
    return next((one for one in containers if one.get("name") == name), containers[0])


def _entry(configmap: str, key: str, value: object) -> ConfigState:
    text = None if value is None else str(value)
    digest = None if text is None else hashlib.sha256(text.encode()).hexdigest()
    return ConfigState(
        configmap=configmap,
        key=key,
        value=None if text is not None and len(text) > MAX_VALUE_CHARS else text,
        sha256=digest,
    )


def _canonical(value: object) -> str | None:
    """A map as one deterministic string, so two reads of an unchanged object compare equal."""
    return None if value is None else json.dumps(value, sort_keys=True, separators=(",", ":"))


def _read(namespace: str, kind: str, name: str) -> dict | None:
    try:
        return json.loads(_kubectl(("get", f"{kind}/{name}", "--namespace", namespace, "--output", "json")))
    except (EpisodeError, json.JSONDecodeError) as exc:
        logger.info("no %s/%s in %s to snapshot: %s", kind, name, namespace, exc)
        return None


SNAPSHOT_READ_ATTEMPTS = int(os.environ.get("MARATHON_SNAPSHOT_READ_ATTEMPTS", "3"))
"""How many times one snapshot read is attempted before its failure is called real."""

SNAPSHOT_READ_BACKOFF_S = float(os.environ.get("MARATHON_SNAPSHOT_READ_BACKOFF_S", "2.0"))
"""Seconds between those attempts."""


@dataclass
class _CaptureBudget:
    """Whether one capture has already spent its retry budget on a read that never came back."""

    spent: bool = False


_budget = _CaptureBudget()


def _kubectl(argv: tuple[str, ...]) -> str:
    """One read, raising the harness's own error so `FeatureFlags` can absorb a missing flagd."""
    last: Exception | None = None
    for attempt in range(1, SNAPSHOT_READ_ATTEMPTS + 1):
        try:
            return subprocess.run(
                ["kubectl", *argv],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=TIMEOUT_S,
                check=True,
            ).stdout
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            detail = (getattr(exc, "stderr", "") or "").strip()
            last = EpisodeError(f"kubectl {' '.join(argv)}: {detail or exc}")
            no_verdict = isinstance(exc, subprocess.TimeoutExpired) or is_transient(last)
            if not no_verdict or attempt == SNAPSHOT_READ_ATTEMPTS or _budget.spent:
                _budget.spent = _budget.spent or attempt == SNAPSHOT_READ_ATTEMPTS
                raise last from exc
            logger.info("snapshot read %s did not reach a verdict (attempt %d); retrying", argv[1], attempt)
            time.sleep(SNAPSHOT_READ_BACKOFF_S)
    raise last if last else EpisodeError("kubectl: no attempt was made")
