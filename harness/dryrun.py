"""Provide simulated services for testing the harness without a cluster."""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from envs.telemetry.deploy import pack_rule_ids
from harness.config import EpisodeConfig, ProbeSpec, ScheduledProblem
from harness.config_edits import SERVICE_KINDS, ConfigEdit
from harness.episode import Environment, Injection
from harness.flags import FLAGD_CONFIGMAP, FLAGS, OFF, consumers
from scoring.records import ConfigState

logger = logging.getLogger("marathon.harness.dryrun")

STUB_DIFF = "--- a/src/stub\n+++ b/src/stub\n"
"""What a stub `submit_patch` leaves in the incident's workspace, so a resolution snapshot carries a culprit diff of the shape the code predicate's golden-hunk pre-pass reads."""


@dataclass
class StubWorld:
    """The little state a stub needs to make the drill's story hang together."""

    faulted: bool = False
    replicas: int = 1
    firing_rules: tuple[str, ...] = ("HighRequestErrorRate", "HighRequestLatency")
    """The two a fault makes fire."""
    namespace: str = "astronomy-shop"
    service: str = "frontend"
    scored: dict[str, list[tuple[float, float]]] = field(default_factory=dict)
    active_faults: set[str] = field(default_factory=set)
    """Probe paths currently faulted, one per injected problem — the continuous runner's per-key equivalent of the single-problem ``broken`` flag."""
    flag_variants: dict[str, str] = field(default_factory=lambda: dict.fromkeys(FLAGS, OFF))
    """Every feature flag at its healthy baseline, so the recorder's config snapshot has something to record and `set_feature_flag` has something to move."""

    @property
    def broken(self) -> bool:
        return self.faulted and self.replicas == 0


class StubConfigEdits:
    """The typed configuration mutations, with the cluster reads answered rather than made."""

    def __init__(self, world: StubWorld) -> None:
        self._world = world

    def targets(self, edit: ConfigEdit) -> tuple[str, ...]:
        return (self._world.service,) if edit.kind == "configmap_key" else (edit.name,)

    def apply(self, edit: ConfigEdit) -> dict:
        logger.info("stub: update_config %s on %s", edit.kind, edit.name)
        rolled = () if edit.kind in SERVICE_KINDS else self.targets(edit)
        return {"kind": edit.kind, "target": edit.name, "rolled": rolled, "stdout": f"{edit.name} patched"}


class StubPrometheus:
    """Answers the four endpoints the harness reads."""

    def __init__(self, world: StubWorld) -> None:
        self._world = world

    def rule_groups(self) -> list[dict]:
        """The tracked pack, as loaded: preflight refuses a release naming a rule the cluster has not loaded, so the stub carries the pack it stands in for."""
        return [{"name": "stub", "rules": [{"name": name} for name in pack_rule_ids()]}]

    def query(self, expression: str) -> list[dict]:
        if expression.startswith("ALERTS"):
            # Prometheus publishes its alerts as a series too, and that series is the only read-tier way to learn that an alert has stopped firing (`baselines/lifecycle.py`).
            return [
                {"metric": {"__name__": "ALERTS", "alertstate": alert["state"], **alert["labels"]}, "value": [0.0, "1"]}
                for alert in self.alerts()
            ]
        return [{"value": [0.0, "12.5"]}]

    def alerts(self) -> list[dict]:
        if not (self._world.broken or self._world.active_faults):
            return []
        return [
            {"state": "firing", "labels": {"alertname": name, "severity": "critical", **self._grouping(name)}}
            for name in self._world.firing_rules
        ]

    def _grouping(self, rule: str) -> dict[str, str]:
        """The labels the frozen pack's rule of this name actually groups by."""
        labels = {"k8s_namespace_name": self._world.namespace}
        if rule in ("HighRequestLatency", "ServiceLatencyElevated", "MessageConsumerLag"):
            labels["service_name"] = self._world.service
        return labels

    def query_range(
        self, expression: str, start_unix: float, end_unix: float, step_s: float
    ) -> list[tuple[float, float]]:
        """A flat grid, so the exported series exercise the same join the live ones will."""
        points = []
        timestamp = start_unix
        while timestamp <= end_unix:
            points.append((timestamp, 10.0 if "rate" in expression else 0.0))
            timestamp += step_s
        return points


class StubLoki:
    """Answers the two endpoints the harness reads, with the fault visible in the logs."""

    def __init__(self, world: StubWorld) -> None:
        self._world = world

    def labels(self) -> list[str]:
        return ["k8s_namespace_name", "k8s_deployment_name"]

    def search(self, expression: str, lookback_minutes: int, limit: int) -> list[dict]:
        line = "stub: connection refused" if self._world.broken else "stub: request served"
        return [{"stream": {"source": "stub"}, "values": [["0", line]]}]


class StubJaeger:
    """Answers the three endpoints the harness reads, with one service and one edge."""

    def __init__(self, world: StubWorld) -> None:
        self._world = world

    def services(self) -> list[str]:
        return ["frontend", "checkout"]

    def traces(self, service: str, lookback_minutes: int) -> list[dict]:
        if self._world.broken:
            return []
        return [{"traceID": "stub-trace", "spans": [{"operationName": f"GET /{service}"}]}]

    def dependencies(self, lookback_minutes: int) -> list[dict]:
        return [{"parent": "frontend", "child": "checkout", "callCount": 1}]


def stub_config_state(world: StubWorld, services: tuple[str, ...]) -> tuple[ConfigState, ...]:
    """The same shape the live snapshot records: every flag, then one field per watched service."""
    entries = [
        ConfigState(configmap=FLAGD_CONFIGMAP, key=f"flags.{flag}.defaultVariant", value=variant)
        for flag, variant in sorted(world.flag_variants.items())
    ]
    entries += [
        ConfigState(configmap=f"deployment/{service}", key="readinessProbe.httpGet.port", value="8080")
        for service in sorted(services)
    ]
    return tuple(entries)


def dry_run_environment(config: EpisodeConfig, world: StubWorld | None = None) -> Environment:
    """The stub world, wired into the same seam the live cluster uses."""
    # The stub's alerts carry a namespace label, and the ledger now carries the episode's, so the two have to agree or every alert reads as another zone's.
    world = world if world is not None else StubWorld(namespace=config.namespace)

    def apply_fault() -> None:
        world.faulted = True
        world.replicas = 0
        logger.info("stub: fault applied")

    def revert_fault() -> None:
        world.faulted = False
        logger.info("stub: fault reverted")

    def kubectl(argv: tuple[str, ...]) -> str:
        """A stub cluster answers every read the same way: it has nothing to show."""
        logger.info("stub: kubectl %s", " ".join(argv))
        if argv[:1] == ("get",) and "/" not in argv[1] and "json" in argv:
            return '{"items": []}'
        return f"stub cluster: kubectl {' '.join(argv)}"

    def scale(namespace: str, name: str, replicas: int) -> str:
        world.replicas = replicas
        logger.info("stub: scaled %s to %d", name, replicas)
        return f"deployment.apps/{name} scaled"

    def code_search(service: str, query: str) -> dict:
        return {"service": service, "matches": [], "truncated": False}

    def read_source_file(service: str, path: str) -> dict:
        return {"service": service, "path": path, "content": "stub source\n"}

    def propose_patch(service: str, patch: str, incident_id: str) -> dict:
        return {"service": service, "changed_files": [f"src/{service}/stub"], "patch_id": "dryrun"}

    def build_service_image(service: str, incident_id: str) -> dict:
        logger.info("stub: built service image %s", service)
        return {
            "service": service,
            "image": f"stub/core-app:dryrun-{service}",
            "image_id": f"sha256:stub-{service}",
            "source_commit": "dryrun",
        }

    def submit_patch(service: str, patch: str, incident_id: str, on_rollout: Callable[[str], None]) -> dict:
        """The whole fix-forward pipeline, stubbed — including both of its rollout events."""
        image = f"stub/core-app:dryrun-patched-{service}"
        logger.info("stub: submitted a patch to %s as %s", service, image)
        on_rollout("rollout_started")
        on_rollout("rollout_complete")
        return {
            "service": service,
            "changed_files": [f"src/{service}/stub"],
            "patch_id": "dryrun",
            "image": image,
            "image_id": f"sha256:stub-{service}",
            "source_commit": "dryrun",
            "published": "load",
            "namespace": config.namespace,
            "serving_pods": [f"{service}-dryrun"],
        }

    def set_feature_flag(flag: str, variant: str) -> dict:
        world.flag_variants[flag] = variant
        logger.info("stub: set %s to %s", flag, variant)
        return {"flag": flag, "variant": variant, "rolled": consumers(flag)}

    def probe(spec: ProbeSpec) -> tuple[str, str]:
        if world.broken:
            return "red", f"GET {spec.path} -> 500"
        return "green", f"GET {spec.path} -> 200"

    def probe_at(url: str, spec: ProbeSpec) -> tuple[str, str]:
        """The continuous runner's probe: red while this problem's own fault is active."""
        if spec.path in world.active_faults:
            return "red", f"GET {spec.path} -> 500"
        return "green", f"GET {spec.path} -> 200"

    def make_injection(scheduled: ScheduledProblem) -> Injection:
        path = scheduled.spec.probe.path
        pid = scheduled.spec.problem_id

        def apply() -> None:
            world.active_faults.add(path)
            logger.info("stub: injected %s", pid)

        def revert() -> None:
            world.active_faults.discard(path)
            logger.info("stub: reverted %s", pid)

        return Injection(apply=apply, revert=revert)

    injections = {(s.spec.problem_id, s.spec.occurrence_index): make_injection(s) for s in config.problems}

    return Environment(
        prometheus=StubPrometheus(world),
        loki=StubLoki(world),
        jaeger=StubJaeger(world),
        apply_fault=apply_fault,
        revert_fault=revert_fault,
        scale=scale,
        kubectl=kubectl,
        list_source_files=lambda service, directory, limit: {
            "service": service,
            "directory": directory,
            "files": [],
            "truncated": False,
        },
        code_search=code_search,
        read_source_file=read_source_file,
        propose_patch=propose_patch,
        build_service_image=build_service_image,
        submit_patch=submit_patch,
        config_edits=StubConfigEdits(world),
        set_feature_flag=set_feature_flag,
        image_digests=lambda namespace, services: {service: f"stub/{service}:1.0" for service in services},
        config_state=lambda namespace, services: stub_config_state(world, services),
        culprit_diff=lambda incident_id: None if incident_id is None else "--- a/src/stub\n+++ b/src/stub\n",
        probe=probe,
        injections=injections,
        probe_at=probe_at,
        close=lambda: None,
    )
