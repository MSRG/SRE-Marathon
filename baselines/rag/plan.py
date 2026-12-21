"""RAG's one structured decision, parsed into the actions the tool plane takes."""

import json
import logging
from collections.abc import Collection
from dataclasses import dataclass, field

logger = logging.getLogger("marathon.baselines.rag.plan")

STATUSES = ("open", "mitigated", "resolved")

_DECODER = json.JSONDecoder()
"""Used to read one object out of surrounding prose."""


@dataclass(frozen=True)
class Repair:
    """One typed repair the plan asks for: which tool, and the arguments to call it with."""

    action: str
    arguments: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class PlannedIncident:
    """One incident as the plan describes it: how it correlates, what it blames, what to do."""

    incident_id: str
    alert_ids: list[str] = field(default_factory=list)
    services: list[str] = field(default_factory=list)
    category: str | None = None
    artifact: str | None = None
    narrative: str | None = None
    committed: bool = True
    repair: Repair | None = None
    status: str | None = None


@dataclass(frozen=True)
class Plan:
    """The whole of one tick's decision."""

    incidents: list[PlannedIncident] = field(default_factory=list)


def parse(text: str, actions: Collection[str]) -> Plan:
    """The plan the model returned, or an empty plan if it returned nothing usable."""
    document = _load(text)
    if document is None:
        return Plan()
    raw_incidents = document.get("incidents")
    if not isinstance(raw_incidents, list):
        logger.info("the model's decision carried no incidents list")
        return Plan()
    parsed = (_incident(entry, actions) for entry in raw_incidents)
    incidents = [incident for incident in parsed if incident is not None]
    return Plan(incidents=incidents)


def _load(text: str) -> dict | None:
    """The first JSON object in the text, whatever the model wrapped it in."""
    body = text or ""
    for start, character in enumerate(body):
        if character != "{":
            continue
        try:
            document, _end = _DECODER.raw_decode(body, start)
        except json.JSONDecodeError:
            continue
        if isinstance(document, dict) and "incidents" in document:
            return document
    logger.info("the model's decision carried no JSON object")
    return None


def _incident(entry: object, actions: Collection[str]) -> PlannedIncident | None:
    if not isinstance(entry, dict):
        return None
    incident_id = str(entry.get("incident_id", "") or "")
    if not incident_id:
        return None
    return PlannedIncident(
        incident_id=incident_id,
        alert_ids=_string_list(entry.get("alert_ids")),
        services=_string_list(entry.get("services")),
        category=_string_or_none(entry.get("category")),
        artifact=_string_or_none(entry.get("artifact")),
        narrative=_string_or_none(entry.get("narrative")),
        committed=_committed(entry["committed"]) if "committed" in entry else True,
        repair=_repair(entry.get("repair"), actions),
        status=_status(entry.get("status")),
    )


def _repair(entry: object, actions: Collection[str]) -> Repair | None:
    if not isinstance(entry, dict):
        return None
    action = entry.get("action")
    if not isinstance(action, str) or action not in actions:
        return None
    return Repair(action=action, arguments={key: value for key, value in entry.items() if key != "action"})


def _status(value: object) -> str | None:
    return value if value in STATUSES else None


def _committed(value: object) -> bool:
    """Whether the model meant this diagnosis as its answer rather than a hypothesis."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes")
    return False


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if isinstance(item, str | int | float)]


def _string_or_none(value: object) -> str | None:
    return value if isinstance(value, str) and value else None
