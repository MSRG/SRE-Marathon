"""Discover current Kubernetes resources without changing the requested target."""

import json
from collections.abc import Callable
from datetime import UTC, datetime

from harness.errors import EpisodeError

KUBERNETES_KINDS = (
    "deployment",
    "pod",
    "service",
    "replicaset",
    "statefulset",
    "configmap",
    "event",
    "networkpolicy",
    "role",
    "rolebinding",
)
DISCOVERABLE_KINDS = (*KUBERNETES_KINDS, "job")
MAX_LIST_ITEMS = 100


def read(kubectl: Callable[[tuple[str, ...]], str], argv: tuple[str, ...]) -> str:
    try:
        return kubectl(argv)
    except Exception as exc:
        if "NotFound" not in str(exc):
            raise
        raise EpisodeError(
            f"{exc}\nThe requested object is absent; this may itself be fault evidence. "
            "Use kubectl_list in the episode namespace to discover current names, kinds, containers and owners. "
            "A historical alert's Pod may have been replaced. A container name is not a Deployment name. "
            "No alternate resource was queried automatically."
        ) from exc


def list_resources(
    kubectl: Callable[[tuple[str, ...]], str], namespace: str, kind: str, label_selector: str, limit: int
) -> dict:
    argv = ("get", kind, "--namespace", namespace, "-o", "json")
    if label_selector:
        argv += (f"--selector={label_selector}",)
    payload = json.loads(read(kubectl, argv))
    items = payload["items"]
    return {
        "namespace": namespace,
        "kind": kind,
        "observed_at": datetime.now(UTC).isoformat(),
        "items": [_summary(item, kind) for item in items[:limit]],
        "total_items": len(items),
        "truncated": len(items) > limit,
    }


def _summary(item: dict, fallback_kind: str) -> dict:
    metadata, spec, status = item.get("metadata", {}), item.get("spec", {}), item.get("status", {})
    pod = spec.get("template", {}).get("spec", spec)
    return {
        "kind": item.get("kind", fallback_kind),
        "name": metadata.get("name"),
        "namespace": metadata.get("namespace"),
        "labels": metadata.get("labels", {}),
        "owner_references": metadata.get("ownerReferences", []),
        **(
            {"revision": metadata.get("annotations", {}).get("deployment.kubernetes.io/revision")}
            if item.get("kind", fallback_kind).lower() == "replicaset"
            else {}
        ),
        "deletion_timestamp": metadata.get("deletionTimestamp"),
        "selector": spec.get("selector"),
        "containers": [container["name"] for container in pod.get("containers", [])],
        "init_containers": [container["name"] for container in pod.get("initContainers", [])],
        "status": {
            key: status[key]
            for key in (
                "phase",
                "replicas",
                "readyReplicas",
                "availableReplicas",
                "active",
                "succeeded",
                "failed",
                "conditions",
                "containerStatuses",
                "initContainerStatuses",
            )
            if key in status
        },
    }
