"""Serializable state and decision schemas for the ORBIT runtime."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, ClassVar

SCHEMA_VERSION = 1
JsonObject = dict[str, Any]


class SchemaError(ValueError):
    """Raised when persisted or model-produced data violates a schema."""


class UnsupportedSchemaVersion(SchemaError):
    """Raised when data was written by a newer, unsupported schema."""


class TaskStatus(StrEnum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    BLOCKED = "blocked"
    DONE = "done"


class IncidentStatus(StrEnum):
    OPEN = "open"
    MITIGATED = "mitigated"
    VALIDATING = "validating"
    RESOLVED = "resolved"


class WakeEnding(StrEnum):
    FINISHED = "finished"
    CONSTRAINT_MET = "constraint_met"
    RUN_EXHAUSTION = "run_exhaustion"


def _require_non_empty(name: str, value: str) -> None:
    if not value.strip():
        raise SchemaError(f"{name} must not be empty")


def _required_string(data: JsonObject, name: str) -> str:
    value = data[name]
    if not isinstance(value, str):
        raise SchemaError(f"{name} must be a string")
    return value


def _optional_string(data: JsonObject, name: str) -> str | None:
    value = data.get(name)
    if value is not None and not isinstance(value, str):
        raise SchemaError(f"{name} must be a string or null")
    return value


def _integer(value: Any, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise SchemaError(f"{name} must be an integer")
    return value


def _schema_version(data: JsonObject) -> int:
    version = data.get("schema_version", SCHEMA_VERSION)
    if not isinstance(version, int) or isinstance(version, bool):
        raise SchemaError("schema_version must be an integer")
    if version > SCHEMA_VERSION:
        raise UnsupportedSchemaVersion(f"schema version {version} is newer than supported version {SCHEMA_VERSION}")
    if version < 1:
        raise SchemaError("schema_version must be greater than zero")
    return version


def _objects(value: Any, name: str) -> tuple[JsonObject, ...]:
    if not isinstance(value, (list, tuple)):
        raise SchemaError(f"{name} must be a list")
    if not all(isinstance(item, dict) for item in value):
        raise SchemaError(f"every item in {name} must be an object")
    return tuple(dict(item) for item in value)


def _strings(value: Any, name: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or not all(isinstance(item, str) for item in value):
        raise SchemaError(f"{name} must be a list of strings")
    return tuple(value)


@dataclass(frozen=True)
class TickInput:
    tick_id: str
    occurred_at: str
    alerts: tuple[JsonObject, ...] = ()
    customer_reports: tuple[JsonObject, ...] = ()

    def __post_init__(self) -> None:
        _require_non_empty("tick_id", self.tick_id)
        _require_non_empty("occurred_at", self.occurred_at)

    def to_dict(self) -> JsonObject:
        return {
            "schema_version": SCHEMA_VERSION,
            "tick_id": self.tick_id,
            "occurred_at": self.occurred_at,
            "alerts": list(self.alerts),
            "customer_reports": list(self.customer_reports),
        }

    @classmethod
    def from_dict(cls, data: JsonObject) -> TickInput:
        _schema_version(data)
        return cls(
            tick_id=_required_string(data, "tick_id"),
            occurred_at=_required_string(data, "occurred_at"),
            alerts=_objects(data.get("alerts", []), "alerts"),
            customer_reports=_objects(data.get("customer_reports", []), "customer_reports"),
        )


@dataclass(frozen=True)
class AgendaTask:
    task_id: str
    kind: str
    goal: str
    priority: int
    status: TaskStatus = TaskStatus.PENDING
    incident_id: str | None = None
    created_tick_id: str | None = None
    attempts: int = 0

    def __post_init__(self) -> None:
        _require_non_empty("task_id", self.task_id)
        _require_non_empty("kind", self.kind)
        _require_non_empty("goal", self.goal)
        if self.attempts < 0:
            raise SchemaError("attempts must not be negative")

    def to_dict(self) -> JsonObject:
        return {
            "task_id": self.task_id,
            "kind": self.kind,
            "goal": self.goal,
            "priority": self.priority,
            "status": self.status.value,
            "incident_id": self.incident_id,
            "created_tick_id": self.created_tick_id,
            "attempts": self.attempts,
        }

    @classmethod
    def from_dict(cls, data: JsonObject) -> AgendaTask:
        return cls(
            task_id=_required_string(data, "task_id"),
            kind=_required_string(data, "kind"),
            goal=_required_string(data, "goal"),
            priority=_integer(data["priority"], "priority"),
            status=TaskStatus(data.get("status", TaskStatus.PENDING)),
            incident_id=_optional_string(data, "incident_id"),
            created_tick_id=_optional_string(data, "created_tick_id"),
            attempts=_integer(data.get("attempts", 0), "attempts"),
        )


@dataclass(frozen=True)
class Incident:
    incident_id: str
    status: IncidentStatus = IncidentStatus.OPEN
    discovery_source: str = "unknown"
    priority: int = 0
    attribution_ids: tuple[str, ...] = ()
    zone: str | None = None
    service: str | None = None
    layer: str | None = None
    fault_family: str | None = None
    implicated_change_id: str | None = None
    causal_path: tuple[JsonObject, ...] = ()
    narrative: str = "unknown, investigating"
    alternate_hypotheses: tuple[str, ...] = ()
    remediation_program: tuple[JsonObject, ...] = ()
    validation_state: str = "not_started"
    green_observations: int = 0
    opened_at: str | None = None
    closed_at: str | None = None
    disposition: str | None = None

    def __post_init__(self) -> None:
        _require_non_empty("incident_id", self.incident_id)
        if self.green_observations < 0:
            raise SchemaError("green_observations must not be negative")

    def to_dict(self) -> JsonObject:
        return {
            "incident_id": self.incident_id,
            "status": self.status.value,
            "discovery_source": self.discovery_source,
            "priority": self.priority,
            "attribution_ids": list(self.attribution_ids),
            "location": {"zone": self.zone, "service": self.service, "layer": self.layer},
            "fault_family": self.fault_family,
            "implicated_change_id": self.implicated_change_id,
            "causal_path": list(self.causal_path),
            "narrative": self.narrative,
            "alternate_hypotheses": list(self.alternate_hypotheses),
            "remediation_program": list(self.remediation_program),
            "validation_state": self.validation_state,
            "green_observations": self.green_observations,
            "opened_at": self.opened_at,
            "closed_at": self.closed_at,
            "disposition": self.disposition,
        }

    @classmethod
    def from_dict(cls, data: JsonObject) -> Incident:
        location = data.get("location", {})
        if not isinstance(location, dict):
            raise SchemaError("location must be an object")
        return cls(
            incident_id=_required_string(data, "incident_id"),
            status=IncidentStatus(data.get("status", IncidentStatus.OPEN)),
            discovery_source=_required_string(
                {"discovery_source": data.get("discovery_source", "unknown")}, "discovery_source"
            ),
            priority=_integer(data.get("priority", 0), "priority"),
            attribution_ids=_strings(data.get("attribution_ids", []), "attribution_ids"),
            zone=_optional_string(location, "zone"),
            service=_optional_string(location, "service"),
            layer=_optional_string(location, "layer"),
            fault_family=_optional_string(data, "fault_family"),
            implicated_change_id=_optional_string(data, "implicated_change_id"),
            causal_path=_objects(data.get("causal_path", []), "causal_path"),
            narrative=_required_string({"narrative": data.get("narrative", "unknown, investigating")}, "narrative"),
            alternate_hypotheses=_strings(data.get("alternate_hypotheses", []), "alternate_hypotheses"),
            remediation_program=_objects(data.get("remediation_program", []), "remediation_program"),
            validation_state=_required_string(
                {"validation_state": data.get("validation_state", "not_started")}, "validation_state"
            ),
            green_observations=_integer(data.get("green_observations", 0), "green_observations"),
            opened_at=_optional_string(data, "opened_at"),
            closed_at=_optional_string(data, "closed_at"),
            disposition=_optional_string(data, "disposition"),
        )


@dataclass(frozen=True)
class ToolDecision:
    decision_type: ClassVar[str] = "tool_call"

    task_id: str
    tool: str
    arguments: JsonObject
    expected_effect: str
    incident_id: str | None = None
    check_after: JsonObject | None = None

    def __post_init__(self) -> None:
        _require_non_empty("task_id", self.task_id)
        _require_non_empty("tool", self.tool)
        _require_non_empty("expected_effect", self.expected_effect)

    def to_dict(self) -> JsonObject:
        return {
            "type": self.decision_type,
            "task_id": self.task_id,
            "incident_id": self.incident_id,
            "tool": self.tool,
            "arguments": self.arguments,
            "expected_effect": self.expected_effect,
            "check_after": self.check_after,
        }

    @classmethod
    def from_dict(cls, data: JsonObject) -> ToolDecision:
        arguments = data.get("arguments", {})
        check_after = data.get("check_after")
        if not isinstance(arguments, dict):
            raise SchemaError("arguments must be an object")
        if check_after is not None and not isinstance(check_after, dict):
            raise SchemaError("check_after must be an object or null")
        return cls(
            task_id=_required_string(data, "task_id"),
            incident_id=_optional_string(data, "incident_id"),
            tool=_required_string(data, "tool"),
            arguments=dict(arguments),
            expected_effect=_required_string(data, "expected_effect"),
            check_after=dict(check_after) if check_after is not None else None,
        )


@dataclass(frozen=True)
class FinishDecision:
    decision_type: ClassVar[str] = "finish"

    reason: str
    agenda: tuple[AgendaTask, ...] = ()
    mapping: tuple[JsonObject, ...] = ()
    claims: tuple[JsonObject, ...] = ()
    ending: WakeEnding = WakeEnding.CONSTRAINT_MET

    def __post_init__(self) -> None:
        _require_non_empty("reason", self.reason)
        task_ids = [task.task_id for task in self.agenda]
        if len(task_ids) != len(set(task_ids)):
            raise SchemaError("finish agenda task IDs must be unique")

    def to_dict(self) -> JsonObject:
        return {
            "type": self.decision_type,
            "reason": self.reason,
            "agenda": [task.to_dict() for task in self.agenda],
            "mapping": list(self.mapping),
            "claims": list(self.claims),
            "ending": self.ending.value,
        }

    @classmethod
    def from_dict(cls, data: JsonObject) -> FinishDecision:
        agenda = data.get("agenda", [])
        if not isinstance(agenda, (list, tuple)):
            raise SchemaError("agenda must be a list")
        return cls(
            reason=_required_string(data, "reason"),
            agenda=tuple(AgendaTask.from_dict(item) for item in agenda),
            mapping=_objects(data.get("mapping", []), "mapping"),
            claims=_objects(data.get("claims", []), "claims"),
            ending=WakeEnding(data.get("ending", WakeEnding.CONSTRAINT_MET)),
        )


Decision = ToolDecision | FinishDecision


def decision_from_dict(data: JsonObject) -> Decision:
    decision_type = data.get("type")
    if decision_type == ToolDecision.decision_type:
        return ToolDecision.from_dict(data)
    if decision_type == FinishDecision.decision_type:
        return FinishDecision.from_dict(data)
    raise SchemaError(f"unknown decision type: {decision_type!r}")


@dataclass(frozen=True)
class OrbitState:
    schema_version: int = SCHEMA_VERSION
    revision: int = 0
    last_tick_id: str | None = None
    quiet_ticks: int = 0
    agenda: tuple[AgendaTask, ...] = ()
    incidents: tuple[Incident, ...] = ()
    pending_validation_incident_ids: tuple[str, ...] = ()
    scored_mapping: JsonObject = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise UnsupportedSchemaVersion(
                f"state schema version {self.schema_version} does not match supported version {SCHEMA_VERSION}"
            )
        if self.revision < 0:
            raise SchemaError("revision must not be negative")
        if self.quiet_ticks < 0:
            raise SchemaError("quiet_ticks must not be negative")
        task_ids = [task.task_id for task in self.agenda]
        if len(task_ids) != len(set(task_ids)):
            raise SchemaError("agenda task IDs must be unique")
        incident_ids = [incident.incident_id for incident in self.incidents]
        if len(incident_ids) != len(set(incident_ids)):
            raise SchemaError("incident IDs must be unique")
        missing_task_incidents = {
            task.incident_id
            for task in self.agenda
            if task.incident_id is not None and task.incident_id not in incident_ids
        }
        if missing_task_incidents:
            raise SchemaError(f"agenda references unknown incidents: {sorted(missing_task_incidents)}")
        missing_validation_incidents = set(self.pending_validation_incident_ids) - set(incident_ids)
        if missing_validation_incidents:
            raise SchemaError(
                f"pending validation references unknown incidents: {sorted(missing_validation_incidents)}"
            )
        if not all(
            isinstance(incident_id, str)
            and isinstance(alert_ids, list)
            and all(isinstance(alert_id, str) for alert_id in alert_ids)
            for incident_id, alert_ids in self.scored_mapping.items()
        ):
            raise SchemaError("scored_mapping must map incident IDs to lists of alert IDs")

    def to_dict(self) -> JsonObject:
        return {
            "schema_version": self.schema_version,
            "revision": self.revision,
            "last_tick_id": self.last_tick_id,
            "quiet_ticks": self.quiet_ticks,
            "agenda": [task.to_dict() for task in self.agenda],
            "incidents": [incident.to_dict() for incident in self.incidents],
            "pending_validation_incident_ids": list(self.pending_validation_incident_ids),
            "scored_mapping": self.scored_mapping,
        }

    @classmethod
    def from_dict(cls, data: JsonObject) -> OrbitState:
        version = _schema_version(data)
        agenda = data.get("agenda", [])
        incidents = data.get("incidents", [])
        if not isinstance(agenda, (list, tuple)):
            raise SchemaError("agenda must be a list")
        if not isinstance(incidents, (list, tuple)):
            raise SchemaError("incidents must be a list")
        return cls(
            schema_version=version,
            revision=_integer(data.get("revision", 0), "revision"),
            last_tick_id=_optional_string(data, "last_tick_id"),
            quiet_ticks=_integer(data.get("quiet_ticks", 0), "quiet_ticks"),
            agenda=tuple(AgendaTask.from_dict(item) for item in agenda),
            incidents=tuple(Incident.from_dict(item) for item in incidents),
            pending_validation_incident_ids=_strings(
                data.get("pending_validation_incident_ids", []), "pending_validation_incident_ids"
            ),
            scored_mapping=dict(data.get("scored_mapping", {})),
        )


@dataclass(frozen=True)
class TickResult:
    tick_id: str
    status: str
    mapping: tuple[JsonObject, ...] = ()
    claims: tuple[JsonObject, ...] = ()
    remaining_agenda: tuple[AgendaTask, ...] = ()
    budget: JsonObject = field(default_factory=dict)

    def __post_init__(self) -> None:
        _require_non_empty("tick_id", self.tick_id)
        _require_non_empty("status", self.status)

    def to_dict(self) -> JsonObject:
        return {
            "schema_version": SCHEMA_VERSION,
            "tick_id": self.tick_id,
            "status": self.status,
            "mapping": list(self.mapping),
            "claims": list(self.claims),
            "remaining_agenda": [task.to_dict() for task in self.remaining_agenda],
            "budget": self.budget,
        }

    @classmethod
    def from_dict(cls, data: JsonObject) -> TickResult:
        _schema_version(data)
        remaining_agenda = data.get("remaining_agenda", [])
        budget = data.get("budget", {})
        if not isinstance(remaining_agenda, (list, tuple)):
            raise SchemaError("remaining_agenda must be a list")
        if not isinstance(budget, dict):
            raise SchemaError("budget must be an object")
        return cls(
            tick_id=_required_string(data, "tick_id"),
            status=_required_string(data, "status"),
            mapping=_objects(data.get("mapping", []), "mapping"),
            claims=_objects(data.get("claims", []), "claims"),
            remaining_agenda=tuple(AgendaTask.from_dict(item) for item in remaining_agenda),
            budget=dict(budget),
        )
