"""Director actuators for Marathon-native site and topology faults."""

from __future__ import annotations

import yaml
from sregym.service.kubectl import KubeCtl

from faults.adapters import network_partition

APP_ZONE = {
    "astronomy-shop-a": "z-a",
    "astronomy-shop-b": "z-b",
}
OTHER_ZONE = {
    "z-a": "z-b",
    "z-b": "z-a",
}
FAULT_CONTROL_NAMESPACE = "fault-control"


def _validate_namespace(namespace: str) -> None:
    if namespace not in APP_ZONE:
        raise ValueError(f"unsupported Astronomy Shop namespace {namespace!r}")


class NetworkPartitionFaultInjector:
    """Apply one deterministic cross-zone NetworkChaos leg for a site namespace."""

    def __init__(self, namespace: str) -> None:
        _validate_namespace(namespace)
        self.namespace = namespace
        self.source_zone = APP_ZONE[namespace]
        self.target_zone = OTHER_ZONE[self.source_zone]
        self.name = f"marathon-network-partition-{self.source_zone}-to-{self.target_zone}"
        self.kubectl = KubeCtl()

    def inject_fault(self) -> None:
        manifest = network_partition(self.name, self.source_zone, self.target_zone)
        self.kubectl.exec_command_checked(
            "kubectl apply -f -",
            input_data=yaml.safe_dump(manifest, sort_keys=False),
        )

    def recover_fault(self) -> None:
        self.kubectl.exec_command_checked(
            f"kubectl delete networkchaos {self.name} --namespace {FAULT_CONTROL_NAMESPACE}"
        )
