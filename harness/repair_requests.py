"""Explicit inputs for the Astronomy Shop repairs that span multiple resources."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Name = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$", max_length=253)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2400)]


class RepairChanges(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class LoadGeneratorChanges(RepairChanges):
    deployment: Name
    flag: Text
    variant: Name
    locust_host: Text
    remove_environment: list[Text]


class TolerationChanges(RepairChanges):
    deployment: Name
    nodes: Annotated[list[Name], Field(min_length=2, max_length=2)]
    taint: dict[str, str]
    strategy: dict
    tolerations: list[dict] | None


class PriorityChanges(RepairChanges):
    deployment: Name
    priority_classes: Annotated[list[Name], Field(min_length=2, max_length=2)]
    pressure_namespace: Name
    pressure_deployment: Name
    hostname: Name | None
    memory_request: Text | None
    memory_limit: Text | None


class WebhookChanges(RepairChanges):
    configurations: Annotated[
        list[dict[Literal["kind", "name"], str]],
        Field(min_length=1, max_length=4, description="Objects with Kubernetes kind and name."),
    ]
    backend_namespace: Name | None


class ClusterDNSChanges(RepairChanges):
    configmap: Name
    remove_block: Annotated[str, Field(min_length=1, max_length=2400)]


class AdmissionPolicyChanges(RepairChanges):
    namespace: Name
    labels: dict[str, str | None]


class CleanupControllerChanges(RepairChanges):
    cluster_role: Name
    configmap: Name
    add_rule: dict[str, list[str]]


class ValkeyAuthChanges(RepairChanges):
    pod: Name
    authentication: Literal["enabled", "disabled"]


class ValkeyKeysChanges(RepairChanges):
    writer_job: Name
    service: Name
    key_prefix: Text
    key_count: Annotated[int, Field(ge=1, le=4096)]
