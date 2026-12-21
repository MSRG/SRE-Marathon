"""Translate harness alerts and Keep incidents; fingerprints preserve harness alert IDs."""

import logging
from collections.abc import Mapping

from baselines.keep_agent.correlator import KeepIncident

logger = logging.getLogger("marathon.baselines.keep_agent.translate")

UNASSIGNED = "kp-unassigned"
"""Where an alert waits while no Keep rule has grouped it into anything."""


def to_keep_event(alert: dict) -> dict:
    """Convert an alert to an Alertmanager event without harness-relative timestamps."""
    return {
        "status": "firing",
        "fingerprint": str(alert.get("alert_id", "")),
        "labels": {**(alert.get("labels") or {}), "alertname": str(alert.get("rule_id", ""))},
        "annotations": {},
    }


def incident_id_of(number: int) -> str:
    """The incident id this row publishes for the Keep incident with that running number."""
    return f"kp-{number}"


def mapping_from(incidents: list[KeepIncident], extra: Mapping[str, list[str]]) -> dict[str, list[str]]:
    """Assign each alert once: lowest Keep incident number wins, then extra placements."""
    owner = _owner_numbers(incidents)
    mapping: dict[str, list[str]] = {}
    for incident in incidents:
        held = sorted(alert_id for alert_id in set(incident.alert_ids) if owner[alert_id] == incident.number)
        if held:
            mapping[incident_id_of(incident.number)] = held
    placed = set(owner)
    for incident_id, alert_ids in extra.items():
        held = set(alert_ids) - placed
        if not held:
            continue
        mapping[incident_id] = sorted({*mapping.get(incident_id, ()), *held})
        placed |= held
    return mapping


def _owner_numbers(incidents: list[KeepIncident]) -> dict[str, int]:
    """Which Keep incident each alert counts as being in: the lowest-numbered one claiming it."""
    owner: dict[str, int] = {}
    for incident in incidents:
        for alert_id in incident.alert_ids:
            current = owner.get(alert_id)
            if current is None:
                owner[alert_id] = incident.number
            elif current != incident.number:
                logger.info(
                    "alert %s is in Keep incidents %d and %d, so it is mapped under %d alone",
                    alert_id,
                    current,
                    incident.number,
                    min(current, incident.number),
                )
                owner[alert_id] = min(current, incident.number)
    return owner
