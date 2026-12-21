"""Compatible Director fault catalog for every retained fault card."""

from __future__ import annotations

from dataclasses import dataclass, field

from faults.app_patches import load_all as load_app_patches
from faults.patch_campaign.catalog import load_all as load_update_patches

SINGLE_LEG_FAULT_KEYS = frozenset({"service.service_dns_resolution_failure", "service.cluster_dns_nxdomain"})
"""CoreDNS mutations share one recovery snapshot and a cluster-wide lock; never expand them into two legs."""


class CatalogError(ValueError):
    """Unknown or incompatible fault_key / binding."""


@dataclass(frozen=True)
class CatalogEntry:
    fault_key: str
    category: str
    mechanism: str
    injector: str
    inject_method: str
    recover_method: str
    arg_source: str  # "flag" | "targets" | "patch_id" | "none"
    flag: str = ""
    delta: dict[str, object] = field(default_factory=dict)


_OTEL = "sregym.generators.fault.inject_otel:OtelFaultInjector"
_PATCH = "faults.patch_actuator:PatchFaultInjector"
_APP_PATCH = "faults.app_patch_actuator:AppPatchFaultInjector"
_COMPLEX = "faults.complex_actuators"
_NATIVE = "faults.native_actuators"
_SERVICE = "faults.service_actuators:ServiceFaultInjector"
_CLUSTER = "faults.cluster_actuators:ClusterFaultInjector"


def _otel(fault_key: str, flag: str, category: str) -> CatalogEntry:
    return CatalogEntry(
        fault_key=fault_key,
        category=category,
        mechanism="immediate",
        injector=_OTEL,
        inject_method="inject_fault",
        recover_method="recover_fault",
        arg_source="flag",
        flag=flag,
        delta={"kind": "feature_flag", "flag": flag},
    )


def _patch(patch_id: str, category: str, services: tuple[str, ...], injector: str = _PATCH) -> CatalogEntry:
    return CatalogEntry(
        fault_key=f"patch.{patch_id}",
        category=category,
        mechanism="code-patch",
        injector=injector,
        inject_method="inject_patch",
        recover_method="recover_patch",
        arg_source="patch_id",
        delta={"kind": "code-patch", "patch_id": patch_id, "services": list(services)},
    )


def _complex(
    fault_key: str,
    injector: str,
    category: str,
    kind: str,
    *,
    mechanism: str = "immediate",
) -> CatalogEntry:
    """Register a compound actuator whose concrete target list is mandatory."""

    return CatalogEntry(
        fault_key=fault_key,
        category=category,
        mechanism=mechanism,
        injector=f"{_COMPLEX}:{injector}",
        inject_method="inject_fault",
        recover_method="recover_fault",
        arg_source="targets",
        delta={"kind": kind},
    )


def _native(
    fault_key: str,
    injector: str,
    category: str,
    kind: str,
    arg_source: str,
) -> CatalogEntry:
    return CatalogEntry(
        fault_key=fault_key,
        category=category,
        mechanism="immediate",
        injector=f"{_NATIVE}:{injector}",
        inject_method="inject_fault",
        recover_method="recover_fault",
        arg_source=arg_source,
        delta={"kind": kind},
    )


def _service(fault_key: str, method: str, category: str, kind: str) -> CatalogEntry:
    return CatalogEntry(
        fault_key=fault_key,
        category=category,
        mechanism="immediate",
        injector=_SERVICE,
        inject_method=f"inject_{method}",
        recover_method=f"recover_{method}",
        arg_source="targets",
        delta={"kind": kind},
    )


def _cluster(
    fault_key: str,
    method: str,
    category: str,
    kind: str,
    *,
    arg_source: str = "targets",
) -> CatalogEntry:
    return CatalogEntry(
        fault_key=fault_key,
        category=category,
        mechanism="immediate",
        injector=_CLUSTER,
        inject_method=f"inject_{method}",
        recover_method=f"recover_{method}",
        arg_source=arg_source,
        delta={"kind": kind},
    )


CATALOG: dict[str, CatalogEntry] = {
    e.fault_key: e
    for e in (
        _otel("otel.adFailure", "adFailure", "code-bug"),
        _otel("otel.cartFailure", "cartFailure", "code-bug"),
        _otel("otel.paymentFailure", "paymentFailure", "code-bug"),
        _otel("otel.productCatalogFailure", "productCatalogFailure", "code-bug"),
        _otel("otel.recommendationCacheFailure", "recommendationCacheFailure", "code-bug"),
        _otel("otel.imageSlowLoad", "imageSlowLoad", "configuration"),
        _otel("otel.emailMemoryLeak", "emailMemoryLeak", "code-bug"),
        _otel("otel.adManualGc", "adManualGc", "code-bug"),
        _otel("otel.paymentUnreachable", "paymentUnreachable", "dependency"),
        _otel("otel.kafkaQueueProblems", "kafkaQueueProblems", "dependency"),
        _service(
            "service.readiness_probe_misconfiguration",
            "readiness_probe_misconfiguration",
            "configuration",
            "readiness-probe-misconfig",
        ),
        _service("service.missing_service", "missing_service", "deployment", "service-deleted"),
        _service(
            "service.liveness_probe_misconfiguration",
            "liveness_probe_misconfiguration",
            "configuration",
            "liveness-probe-misconfig",
        ),
        _service(
            "service.wrong_service_selector",
            "wrong_service_selector",
            "configuration",
            "service-selector-misconfig",
        ),
        _service(
            "service.wrong_dns_policy",
            "wrong_dns_policy",
            "configuration",
            "dns-policy-misconfig",
        ),
        _service(
            "service.service_dns_resolution_failure",
            "service_dns_resolution_failure",
            "db-network",
            "service-dns-nxdomain",
        ),
        _service(
            "service.sidecar_port_conflict",
            "sidecar_port_conflict",
            "configuration",
            "sidecar-port-conflict",
        ),
        _service(
            "service.service_port_conflict",
            "service_port_conflict",
            "configuration",
            "service-port-conflict",
        ),
        _service(
            "service.wrong_endpoint_port",
            "wrong_endpoint_port",
            "configuration",
            "wrong-endpoint-port",
        ),
        _service(
            "service.wrong_service_target_port",
            "wrong_service_target_port",
            "configuration",
            "wrong-service-target-port",
        ),
        _service(
            "service.resource_request_too_large",
            "resource_request_too_large",
            "configuration",
            "resource-request-too-large",
        ),
        _service(
            "service.memory_limit_too_small",
            "memory_limit_too_small",
            "configuration",
            "memory-limit-too-small",
        ),
        _service(
            "service.missing_configmap",
            "missing_configmap",
            "configuration",
            "missing-configmap",
        ),
        _service(
            "service.configmap_key_drift",
            "configmap_key_drift",
            "configuration",
            "configmap-key-drift",
        ),
        _service(
            "service.network_policy_isolation",
            "network_policy_isolation",
            "db-network",
            "network-policy-isolation",
        ),
        _service(
            "service.cluster_dns_nxdomain",
            "cluster_dns_nxdomain",
            "db-network",
            "cluster-dns-nxdomain",
        ),
        # The per-Deployment families templated on every application.
        _service(
            "service.init_container_rbac_denial",
            "init_container_rbac_denial",
            "auth",
            "init-container-rbac-denial",
        ),
        _service("service.slow_dependency", "slow_dependency", "dependency", "netem-delay"),
        _service("service.lossy_dependency", "lossy_dependency", "dependency", "netem-loss"),
        _service("service.pod_port_exhaustion", "pod_port_exhaustion", "infrastructure", "pod-port-exhaustion"),
        _service(
            "service.missing_toleration",
            "missing_toleration",
            "deployment",
            "missing-toleration",
        ),
        _service(
            "service.service_selects_wrong_pods",
            "service_selects_wrong_pods",
            "configuration",
            "service-selects-wrong-pods",
        ),
        _service(
            "service.psa_blocks_recreation",
            "psa_blocks_recreation",
            "deployment",
            "psa-blocks-recreation",
        ),
        _service(
            "service.rwo_pvc_replica_conflict",
            "rwo_pvc_replica_conflict",
            "deployment",
            "rwo-pvc-replica-conflict",
        ),
        _service(
            "service.pv_affinity_conflict",
            "pv_affinity_conflict",
            "deployment",
            "pv-affinity-conflict",
        ),
        _cluster(
            "cluster.runtime_gogc_misconfiguration",
            "runtime_gogc_misconfiguration",
            "configuration",
            "runtime-gogc-misconfiguration",
        ),
        _cluster(
            "cluster.ephemeral_port_exhaustion",
            "ephemeral_port_exhaustion",
            "infrastructure",
            "ephemeral-port-exhaustion",
        ),
        _cluster(
            "cluster.admission_webhook_outage",
            "admission_webhook_outage",
            "deployment",
            "admission-webhook-outage",
        ),
        _cluster(
            "cluster.admission_webhook_tls_mismatch",
            "admission_webhook_tls_mismatch",
            "deployment",
            "admission-webhook-tls-mismatch",
        ),
        _cluster(
            "cluster.cumulative_admission_timeout",
            "cumulative_admission_timeout",
            "deployment",
            "cumulative-admission-timeout",
        ),
        _cluster(
            "cluster.mutating_webhook_resource_rewrite",
            "mutating_webhook_resource_rewrite",
            "configuration",
            "mutating-webhook-resource-rewrite",
        ),
        _cluster(
            "cluster.controller_rbac_finalizer_deadlock",
            "controller_rbac_finalizer_deadlock",
            "auth",
            "controller-rbac-finalizer-deadlock",
            arg_source="none",
        ),
        _cluster(
            "cluster.priority_preemption_cascade",
            "priority_preemption_cascade",
            "infrastructure",
            "priority-preemption-cascade",
        ),
        _service(
            "service.missing_environment_variable",
            "missing_environment_variable",
            "configuration",
            "missing-environment-variable",
        ),
        _service(
            "service.environment_variable_shadowing",
            "environment_variable_shadowing",
            "configuration",
            "environment-variable-shadowing",
        ),
        _service("service.bad_image_tag", "bad_image_tag", "deployment", "bad-image-tag"),
        _service(
            "service.init_container_dependency_hang",
            "init_container_dependency_hang",
            "deployment",
            "init-container-dependency-hang",
        ),
        _service("service.scale_pods_to_zero", "scale_pods_to_zero", "deployment", "scale-to-zero"),
        _service(
            "service.node_selector_unschedulable",
            "node_selector_unschedulable",
            "deployment",
            "node-selector-unschedulable",
        ),
        _service(
            "service.pod_anti_affinity_deadlock",
            "pod_anti_affinity_deadlock",
            "deployment",
            "pod-anti-affinity-deadlock",
        ),
        _service(
            "service.rolling_update_strategy_stall",
            "rolling_update_strategy_stall",
            "deployment",
            "rolling-update-strategy-stall",
        ),
        _complex(
            "service.high_cpu",
            "ServiceHighCpuFaultInjector",
            "infrastructure",
            "flagd-plus-resource-limit",
        ),
        _complex(
            "complex.failed_readiness_probe",
            "FailedReadinessProbeFaultInjector",
            "configuration",
            "flagd-plus-probe-patch",
        ),
        _complex(
            "complex.valkey_auth_disruption",
            "ValkeyAuthFaultInjector",
            "auth",
            "invalid-valkey-password",
        ),
        _complex(
            "complex.valkey_memory_exhaustion",
            "ValkeyMemoryFaultInjector",
            "infrastructure",
            "benchmark-key-memory-flood",
        ),
        _complex(
            "complex.traffic_overload",
            "TrafficOverloadFaultInjector",
            "infrastructure",
            "flagd-plus-shared-load-generator",
        ),
        _complex(
            "complex.edge_waf_regex_saturation",
            "EdgeWafRegexSaturationFaultInjector",
            "configuration",
            "deployment-plus-crafted-traffic",
            mechanism="deployment-plus-crafted-traffic",
        ),
        _complex(
            "complex.file_descriptor_exhaustion",
            "FileDescriptorExhaustionFaultInjector",
            "infrastructure",
            "deployment-plus-connection-flood",
        ),
        _complex(
            "complex.init_container_rbac_denial",
            "InitContainerRbacDenialFaultInjector",
            "auth",
            "init-container-rbac-denial",
        ),
        _complex(
            "complex.internal_traffic_policy_local",
            "InternalTrafficPolicyLocalFaultInjector",
            "configuration",
            "service-plus-node-pin",
        ),
        _native(
            "chaos.network_partition",
            "NetworkPartitionFaultInjector",
            "db-network",
            "cross-zone-network-partition",
            "none",
        ),
        *(_patch(patch.id, patch.category, patch.services) for patch in load_update_patches()),
        # The second applications' update patches build from the services monorepo.
        *(_patch(patch.id, patch.category, (patch.service,), _APP_PATCH) for patch in load_app_patches()),
    )
}


def resolve_args(entry: CatalogEntry, targets: tuple[str, ...]) -> tuple[object, ...]:
    if entry.arg_source == "flag":
        return (entry.flag,)
    if entry.arg_source == "patch_id":
        services = tuple(str(service) for service in entry.delta["services"])
        if targets and set(targets) != set(services):
            raise CatalogError(f"{entry.fault_key} changes {services}, but binding.targets names {targets}")
        return (str(entry.delta["patch_id"]),)
    if entry.arg_source == "targets":
        if not targets:
            raise CatalogError(f"{entry.fault_key} needs binding.targets (deployment names)")
        return (list(targets),)
    if entry.arg_source == "none":
        if targets:
            raise CatalogError(f"{entry.fault_key} does not accept binding.targets")
        return ()
    raise CatalogError(f"{entry.fault_key} has unknown arg_source {entry.arg_source!r}")


def lookup(fault_key: str) -> CatalogEntry:
    entry = CATALOG.get(fault_key)
    if entry is None:
        raise CatalogError(f"unknown or unsupported fault_key {fault_key!r}; Director v1 supports: {sorted(CATALOG)}")
    return entry
