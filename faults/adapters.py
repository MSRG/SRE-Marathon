from typing import Any

from faults.policy import DEFAULT_AUTO_RECOVER

APP_NAMESPACES = (
    "astronomy-shop-a",
    "astronomy-shop-a-dr",
    "astronomy-shop-b",
    "astronomy-shop-b-dr",
)
APP_NAMESPACE = APP_NAMESPACES[0]
ROUTING_LABEL = "mirage.io/service-endpoint"
ENDPOINT_DRAIN_PATCH = {ROUTING_LABEL: "drained-by-config-divergence"}


def network_partition(
    name: str,
    source_zone: str,
    target_zone: str,
    namespaces: tuple[str, ...] = APP_NAMESPACES,
) -> dict[str, Any]:
    return {
        "apiVersion": "chaos-mesh.org/v1alpha1",
        "kind": "NetworkChaos",
        "metadata": {"name": name, "namespace": "fault-control"},
        "spec": {
            "action": "partition",
            "mode": "all",
            "selector": {
                "namespaces": list(namespaces),
                "nodeSelectors": {"topology.kubernetes.io/zone": source_zone},
            },
            "direction": "both",
            "target": {
                "mode": "all",
                "selector": {
                    "namespaces": list(namespaces),
                    "nodeSelectors": {"topology.kubernetes.io/zone": target_zone},
                },
            },
            "duration": DEFAULT_AUTO_RECOVER,
        },
    }


def routing_label_patches(component: str) -> tuple[dict[str, Any], dict[str, Any]]:
    value = component
    deployment = {
        "spec": {
            "template": {
                "metadata": {
                    "labels": {
                        ROUTING_LABEL: value,
                    }
                }
            }
        }
    }
    service = {"spec": {"selector": {ROUTING_LABEL: value}}}
    return deployment, service
