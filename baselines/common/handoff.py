"""The hand-off: what an external-track agent says at the end of a turn, and its shape as claims."""

import json
import re
from dataclasses import dataclass


class HandoffError(RuntimeError):
    """The turn's answer carried no usable hand-off block."""


FENCE = re.compile(r"```(\w*)[ \t]*\r?\n(.*?)```", re.DOTALL)
"""A fenced block: its info string and its body."""


@dataclass(frozen=True)
class Rca:
    services: tuple[str, ...]
    category: str
    artifact: str
    narrative: str = ""
    committed: bool = True

    def claim(self, incident_id: str) -> dict:
        return {
            "kind": "rca",
            "incident_id": incident_id,
            "services": list(self.services),
            "category": self.category,
            "artifact": self.artifact,
            "narrative": self.narrative,
            "committed": self.committed,
        }


@dataclass(frozen=True)
class IncidentHandoff:
    id: str
    status: str
    rca: Rca | None = None


@dataclass(frozen=True)
class Handoff:
    mapping: dict[str, list[str]]
    incidents: tuple[IncidentHandoff, ...]


def parse(text: str) -> Handoff:
    """The last hand-off block in the answer, or a `HandoffError` saying why there is none."""
    block = _last_block(text)
    if block is None:
        raise HandoffError("missing")
    try:
        data = json.loads(block)
    except json.JSONDecodeError as exc:
        raise HandoffError(f"malformed: {exc.msg} at line {exc.lineno}") from exc
    try:
        return _read(data)
    except (KeyError, TypeError, ValueError) as exc:
        raise HandoffError(f"malformed: {exc}") from exc


def _last_block(text: str) -> str | None:
    """The last ```handoff block; failing that, the last ```json block that carries a mapping."""
    fences = FENCE.findall(text)
    named = [body for info, body in fences if info == "handoff"]
    if named:
        return named[-1]
    fallback = [body for info, body in fences if info == "json" and '"mapping"' in body]
    return fallback[-1] if fallback else None


def _read(data: object) -> Handoff:
    if not isinstance(data, dict):
        raise ValueError("the hand-off must be a JSON object")
    raw_mapping = data.get("mapping", {})
    if not isinstance(raw_mapping, dict):
        raise ValueError("mapping must be an object of incident id to alert ids")
    mapping = {str(incident): _strings(alerts, f"mapping[{incident}]") for incident, alerts in raw_mapping.items()}
    raw_incidents = data.get("incidents", [])
    if not isinstance(raw_incidents, list):
        raise ValueError("incidents must be an array")
    return Handoff(mapping=mapping, incidents=tuple(_incident(entry) for entry in raw_incidents))


def _incident(entry: object) -> IncidentHandoff:
    if not isinstance(entry, dict):
        raise ValueError("each incident must be an object")
    raw_rca = entry.get("rca")
    rca = None
    if raw_rca is not None:
        if not isinstance(raw_rca, dict):
            raise ValueError("rca must be an object")
        rca = Rca(
            services=tuple(_strings(raw_rca["services"], "rca.services")),
            category=str(raw_rca["category"]),
            artifact=str(raw_rca["artifact"]),
            narrative=str(raw_rca.get("narrative", "")),
            committed=bool(raw_rca.get("committed", True)),
        )
    return IncidentHandoff(id=str(entry["id"]), status=str(entry["status"]), rca=rca)


def _strings(value: object, field: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{field} must be an array of strings")
    return list(value)
