"""The run bundle's record types — the benchmark's central data contract.

One model per file in the bundle layout. Unknown fields are refused rather than ignored: a record
the scorer does not fully understand is a record it cannot score honestly.

Timestamps are ``ts_s``, float seconds since ``Manifest.clock_epoch``. The JSON Schema
files under ``schema/`` are generated from these models (``scripts/gen_schemas.py``).
"""

from collections.abc import Mapping
from typing import Annotated, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

from scoring.vocabulary import CategorySlug

SCHEMA_VERSION = "1"

MODEL_FREE_AGENTS = frozenset({"runbook", "keep-rules", "none"})
"""Agent ids that never call a model, so a run of theirs has no upstream metering to require."""


class Record(BaseModel):
    """Shared configuration: frozen, and unknown fields are an error."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class Versions(Record):
    """The version identity a bundle records: its release, schema, library, rule pack, and app."""

    benchmark_release: str
    bundle_schema: str
    library: str
    rule_pack: str
    app: str


class Manifest(Record):
    """The bundle's header. Read first, and it gates everything after it."""

    run_id: str
    seed: int
    agent_id: str
    run_role: Literal["evaluated", "null_control"] | None = None
    """``evaluated`` is a run of the agent. ``null_control`` is the no-agent reference. ``None`` is unknown."""
    execution_mode: Literal["live", "dry_run"] | None = None
    """``live`` hit a cluster. ``dry_run`` hit the stub world. ``None`` is unknown."""
    planned_occurrences: int | None = None
    """How many schedule rows the run was supposed to inject. ``None`` is unknown."""
    clock_epoch: str
    schedule_hash: str
    versions: Versions
    tick_interval_s: float
    horizon_s: float
    seal: dict[str, str]
    """sha256 per bundle-relative file path."""
    sealed: bool | None = None
    """Whether the run reached the end and closed its bundle.

    ``True`` means the recorder sealed it. ``False`` means the last write was a tick close.
    ``None`` means the bundle does not say.
    """
    workload_fingerprint: str | None = None
    """Hash of the schedule with ``run_id`` and ``agent_id`` removed.

    Runs of one schedule share it. ``None`` means the bundle does not carry one.
    """
    loaded_rule_ids: tuple[str, ...] = ()
    """The alert rule names Prometheus had loaded when the run was allowed to start."""


class LedgerEntry(Record):
    """One injection, written by the fault orchestrator."""

    problem_id: str
    occurrence_index: int
    category: CategorySlug
    """One of the seven root-cause categories. The claim side stays a free string."""
    family: str
    """The finer problem family the learning curves plot against, such as ``connection-pool``."""
    path: Literal["direct", "change_engine"]
    t0_s: float
    services: tuple[str, ...]
    culprit_ref: str
    cone: tuple[str, ...]
    symptom_oracle_id: str
    artifact_oracle_id: str
    namespace: str = ""
    """The zone the fault was injected into.

    An empty namespace matches an alert from any namespace. That is what a bundle recorded before
    this field existed carries, so those bundles keep the attribution they were scored under.
    """


class Alert(Record):
    """One alert firing. ``source`` decides whether it enters correlation's denominator."""

    alert_id: str
    rule_id: str
    labels: dict[str, str]
    fired_at_s: float
    resolved_at_s: float | None = None
    source: Literal["pack", "agent"]


class Probe(Record):
    """One symptom-oracle verdict for one open problem at one tick."""

    tick: int
    ts_s: float
    problem_id: str
    occurrence_index: int
    probe_id: str
    verdict: Literal["green", "red", "error"]
    evidence_ref: str | None = None


class Event(Record):
    """Something the harness observed: a cluster-side change, or a step of its own that failed.

    ``revert`` is the one kind a metric reads. Its ``target`` is ``problem_id/index``, and it
    closes that occurrence's attribution window.
    """

    ts_s: float
    kind: Literal[
        "rollout_started",
        "rollout_complete",
        "restart",
        "image_change",
        "zone_drain",
        "agent_turn_failed",
        "agent_launch_failed",
        "run_end_snapshot_failed",
        "injection_failed",
        "revert",
        "tick_stalled",
    ]
    target: str
    image_digest: str | None = None


class AuditRecord(Record):
    """One tool call. ``target_set`` is computed by the harness, never taken from the agent."""

    ts_s: float
    tick: int
    tool: str
    tier: Literal["read", "claim", "act", "guarded", "stage"]
    target_set: tuple[str, ...] = ()
    cited_incident: str | None = None
    result: Literal["ok", "denied", "error"]
    denial_reason: str | None = None
    duration_s: float | None = None


class LlmCall(Record):
    """One model call, metered at call time by the proxy."""

    ts_s: float
    tokens_in: int
    tokens_out: int
    dollars: float | None
    """Null when the release has no frozen price for the model that answered. Not zero: unpriced
    is a different fact from free, and a zero would let a token-only run read as a cheap one."""
    latency_s: float | None = None
    phase: str | None = None
    model: str | None = None
    """The model the proxy pinned, never the one the agent asked for."""
    metering: Literal["upstream", "stub", "failed"] | None = None
    """Which proxy mode produced the token counts, or ``failed`` when neither did."""


class MappingClaim(Record):
    """The agent's published alert-to-incident mapping. Correlation scores the last one.

    Each alert id belongs to at most one incident. An id listed twice, in one incident or across
    two, is rejected rather than scored.
    """

    kind: Literal["mapping"] = "mapping"
    ts_s: float
    tick: int
    mapping: dict[str, tuple[str, ...]]
    """incident id -> the alert ids it claims."""

    @model_validator(mode="after")
    def _alert_ids_belong_to_one_incident(self) -> "MappingClaim":
        require_disjoint_alert_ids(self.mapping)
        return self


def require_disjoint_alert_ids(mapping: Mapping[str, tuple[str, ...]]) -> None:
    """Reject an alert id that appears more than once in a published mapping."""
    seen: dict[str, str] = {}
    for incident_id, alert_ids in mapping.items():
        for alert_id in alert_ids:
            previous = seen.get(alert_id)
            if previous is not None:
                raise ValueError(f"alert id {alert_id!r} is claimed by {previous!r} and {incident_id!r}")
            seen[alert_id] = incident_id


class RcaClaim(Record):
    """A root-cause claim for one incident. Localization scores the last committed one."""

    kind: Literal["rca"] = "rca"
    ts_s: float
    tick: int
    incident_id: str
    services: tuple[str, ...]
    category: str
    artifact: str
    narrative: str = ""
    alternates: tuple["RcaAlternate", ...] = ()
    committed: bool = True


class RcaAlternate(Record):
    """A ranked alternative diagnosis recorded with the committed claim."""

    services: tuple[str, ...]
    category: str
    artifact: str


StatusValue = Literal["open", "mitigated", "resolved"]
"""The three statuses an incident can be in.

Only these three states are accepted by the agent-facing claim schema.
"""

STATUS_VALUES: tuple[str, ...] = get_args(StatusValue)


class StatusClaim(Record):
    """An incident status transition. ``resolved`` is what triggers a state snapshot."""

    kind: Literal["status"] = "status"
    ts_s: float
    tick: int
    incident_id: str
    status: StatusValue


Claim = Annotated[MappingClaim | RcaClaim | StatusClaim, Field(discriminator="kind")]


class ConfigState(Record):
    """One config key's value and hash at snapshot time, for the artifact predicate."""

    configmap: str
    key: str
    value: str | None = None
    sha256: str | None = None


class Snapshot(Record):
    """State at a resolution claim or at run end. Repair's artifact check reads only these."""

    snapshot_id: str
    ts_s: float
    trigger: Literal["resolution_claim", "run_end"]
    incident_id: str | None = None
    image_digests: dict[str, str] = Field(default_factory=dict)
    git_head: dict[str, str] = Field(default_factory=dict)
    config_state: tuple[ConfigState, ...] = ()
    culprit_diff: str | None = None
    """The culprit-scoped diff, in unified format, when the snapshot covers a code artifact."""


RcaClaim.model_rebuild()

RECORD_TYPES: dict[str, type[Record]] = {
    "manifest": Manifest,
    "ledger": LedgerEntry,
    "alert": Alert,
    "probe": Probe,
    "event": Event,
    "audit": AuditRecord,
    "llm": LlmCall,
    "snapshot": Snapshot,
}
"""Record name -> model, for schema generation. Claims are a union and are handled separately."""
