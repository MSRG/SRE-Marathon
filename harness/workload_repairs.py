"""Restore a selected Pod-template field from an owned Deployment revision."""

import json
import re
from collections.abc import Callable
from copy import deepcopy

from faults.kube_conflict import retry_write

RESTORABLE_FIELDS = (
    "container_image",
    "container",
    "init_container",
    "environment_variable",
    "liveness_probe",
    "readiness_probe",
    "port_range",
    "pod_anti_affinity",
    "node_selector",
    "service_route_label",
    "container_ports",
    "pod_annotation",
    "volume_and_mounts",
    "pod_service_account",
)
NAMED_FIELDS = frozenset(
    {"container_image", "container", "init_container", "environment_variable", "pod_annotation", "volume_and_mounts"}
)
CONTAINER_FIELDS = {
    "container_image": "image",
    "liveness_probe": "livenessProbe",
    "readiness_probe": "readinessProbe",
    "container_ports": "ports",
}


def rolling_update_value(value: object) -> int | str:
    if not isinstance(value, str) or not re.fullmatch(r"(0|[1-9][0-9]{0,2})%?", value):
        raise ValueError("rolling update settings must be whole numbers or percentages")
    if value.endswith("%"):
        if int(value[:-1]) > 100:
            raise ValueError("a rolling update percentage cannot exceed 100%")
        return value
    return int(value)


def restore_rolling_strategy(
    kubectl: Callable[[tuple[str, ...]], str], namespace: str, name: str, surge: int | str, unavailable: int | str
) -> dict:
    resource = f"deployment/{name}"
    scope = ("-n", namespace)
    strategy = {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": surge, "maxUnavailable": unavailable}}

    def write() -> bool:
        current = json.loads(kubectl(("get", resource, *scope, "-o", "json")))
        replicas = current["spec"].get("replicas", 1)
        if int(str(surge).rstrip("%")) < 1 or (
            int(unavailable[:-1]) >= 100 if isinstance(unavailable, str) else unavailable >= replicas
        ):
            raise ValueError("the strategy must permit a surge and keep at least one replica available")
        if current["spec"].get("strategy") == strategy:
            return False
        patch = {
            "metadata": {"resourceVersion": current["metadata"]["resourceVersion"]},
            "spec": {"strategy": strategy},
        }
        kubectl(("patch", resource, *scope, "--type=merge", "-p", json.dumps(patch)))
        return True

    changed = retry_write(write, describe=f"{namespace}/{name}")
    return {"deployment": name, "strategy": strategy, "changed": changed}


def _replace_named(current: list[dict], reference: list[dict], name: str) -> list[dict]:
    desired = [item for item in reference if item["name"] == name]
    if len(desired) > 1:
        raise ValueError("the reference revision has duplicate entries for that name")
    result = []
    for item in current:
        if item["name"] == name:
            result.extend(desired)
            desired = []
        else:
            result.append(item)
    if desired:
        # Environment references expand in declaration order. Insert before the next
        # reference entry still present in the live list, preserving unrelated entries.
        position = next(idx for idx, item in enumerate(reference) if item["name"] == name)
        following = {item["name"] for item in reference[position + 1 :]}
        insertion = next((idx for idx, item in enumerate(result) if item["name"] in following), len(result))
        result[insertion:insertion] = desired
    return result


def _merge(current: dict, reference: dict, field: str, member: str, container: str) -> dict:
    if field == "pod_service_account":
        return {
            key: reference.get(key) for key in ("serviceAccountName", "serviceAccount", "automountServiceAccountToken")
        }
    if field == "volume_and_mounts":
        patch = {"volumes": _replace_named(current.get("volumes", []), reference.get("volumes", []), member)}
        for kind in ("containers", "initContainers"):
            if kind not in current:
                continue
            original = {item["name"]: item for item in reference.get(kind, [])}
            containers = deepcopy(current[kind])
            for item in containers:
                previous = original.get(item["name"], {})
                for key in ("volumeMounts", "volumeDevices"):
                    desired = [entry for entry in previous.get(key, []) if entry["name"] == member]
                    mounts = [entry for entry in item.get(key, []) if entry["name"] != member]
                    if key in item or desired:
                        item[key] = mounts + desired
            patch[kind] = containers
        return patch
    if field in ("container", "init_container"):
        key = "containers" if field == "container" else "initContainers"
        return {key: _replace_named(current.get(key, []), reference.get(key, []), member)}
    if field in CONTAINER_FIELDS or field == "environment_variable":
        containers = deepcopy(current["containers"])
        target = next((item for item in containers if item["name"] == container), None)
        original = next((item for item in reference["containers"] if item["name"] == container), None)
        if target is None or original is None:
            raise ValueError("the named container must exist in the live and reference templates")
        if field == "environment_variable":
            target["env"] = _replace_named(target.get("env", []), original.get("env", []), member)
        else:
            key = CONTAINER_FIELDS[field]
            if key in original:
                target[key] = original[key]
            else:
                target.pop(key, None)
        return {"containers": containers}
    if field == "port_range":
        key = "net.ipv4.ip_local_port_range"
        live = current.get("securityContext") or {}
        previous = reference.get("securityContext") or {}
        return {
            "securityContext": {"sysctls": _replace_named(live.get("sysctls", []), previous.get("sysctls", []), key)}
        }
    if field == "pod_anti_affinity":
        previous = (reference.get("affinity") or {}).get("podAntiAffinity")
        if previous is not None:
            live = (current.get("affinity") or {}).get("podAntiAffinity") or {}
            previous = {**dict.fromkeys(live.keys() - previous.keys()), **previous}
        return {"affinity": {"podAntiAffinity": previous}}
    if field == "node_selector":
        desired = reference.get("nodeSelector", {})
        removed = dict.fromkeys((current.get("nodeSelector") or {}).keys() - desired.keys())
        return {"nodeSelector": {**removed, **desired}}
    raise ValueError("unsupported Pod template field")


def restore_workload_field(
    kubectl: Callable[[tuple[str, ...]], str],
    namespace: str,
    name: str,
    reference_name: str,
    field: str,
    member: str,
    container: str,
) -> dict:
    """Copy one field or named member, preserving the other changes on the current Deployment."""
    resource = f"deployment/{name}"
    scope = ("-n", namespace)

    def read(resource_name: str) -> dict:
        return json.loads(kubectl(("get", resource_name, *scope, "-o", "json")))

    reference = read(f"replicaset/{reference_name}")
    owners = reference["metadata"].get("ownerReferences", [])
    previous = reference["spec"]["template"]["spec"]

    def write() -> None:
        deployment = read(resource)
        uid = deployment["metadata"]["uid"]
        if not any(
            owner.get("controller") and owner.get("kind") == "Deployment" and owner.get("uid") == uid
            for owner in owners
        ):
            raise ValueError("the reference ReplicaSet must be owned by the named Deployment")
        current = deployment["spec"]["template"]["spec"]
        if field == "service_route_label":
            key = "marathon.io/service-route"
            if key in deployment["spec"]["selector"].get("matchLabels", {}) or any(
                item.get("key") == key for item in deployment["spec"]["selector"].get("matchExpressions", [])
            ):
                raise ValueError("the route label is part of the Deployment selector")
            value = reference["spec"]["template"]["metadata"].get("labels", {}).get(key)
            template_patch = {"metadata": {"labels": {key: value}}}
        elif field == "pod_annotation":
            value = reference["spec"]["template"].get("metadata", {}).get("annotations", {}).get(member)
            template_patch = {"metadata": {"annotations": {member: value}}}
        else:
            template_patch = {"spec": _merge(current, previous, field, member, container)}
        patch = {
            "metadata": {"resourceVersion": deployment["metadata"]["resourceVersion"]},
            "spec": {"template": template_patch},
        }
        kubectl(("patch", resource, *scope, "--type=merge", "-p", json.dumps(patch)))

    retry_write(write, describe=f"{namespace}/{name}")
    return {"deployment": name, "namespace": namespace, "reference": reference_name, "field": field}
