"""Runbook — the runbook automaton: an alert-name to action table, and no model at all."""

import argparse
import logging
import sys
from dataclasses import dataclass, field

from baselines.common import contract, workspace
from baselines.common.tools import Session
from baselines.runbook import runbook

logger = logging.getLogger("marathon.baselines.runbook")

_INCIDENT_PREFIX = "inc-"
_UNATTRIBUTED = "unattributed"
_REPEAT = "#"
"""What separates an object from which of its incidents this is, in an incident id."""


def run_turn(session: Session, checkpoint: workspace.Checkpoint, turn: int) -> None:
    """One invocation."""
    checkpoint.turn = turn
    batch = session.call("get_alerts").get("alerts", [])
    groups = _correlate(checkpoint, batch)

    try:
        _handle(session, checkpoint, groups)
    finally:
        # The floor runs even if a tool call raised: the mapping and a status for every still-open incident are the two cheapest scored outputs, and leaving them unpublished would score Runbook as an agent that noticed nothing.
        try:
            contract.publish_floor(session, checkpoint)
        finally:
            checkpoint.tokens_used = session.tokens_used
            workspace.save(checkpoint)


@dataclass
class _Group:
    """What this tick knows about one incident: which rules its alerts fired, and what they name."""

    rules: set[str] = field(default_factory=set)
    workload: str | None = None


def _correlate(checkpoint: workspace.Checkpoint, batch: list[dict]) -> dict[str, _Group]:
    """Group the run's alerts into one incident per named object, and note what each incident is."""
    groups: dict[str, _Group] = {}
    assigned = {alert_id: incident.id for incident in checkpoint.incidents.values() for alert_id in incident.alert_ids}
    for alert in batch:
        alert_id = str(alert.get("alert_id", ""))
        if not alert_id:
            continue
        labels = alert.get("labels") or {}
        key = contract.incident_key_of(labels) or _UNATTRIBUTED
        incident = _incident_for(checkpoint, key, assigned.get(alert_id))
        if alert_id not in assigned:
            incident.alert_ids = sorted({*incident.alert_ids, alert_id})
            assigned[alert_id] = incident.id
        group = groups.setdefault(incident.id, _Group())
        group.rules.add(str(alert.get("rule_id", "")))
        group.workload = group.workload or contract.workload_of(labels)
    return groups


def _incident_for(checkpoint: workspace.Checkpoint, key: str, existing_id: str | None) -> workspace.Incident:
    """The incident an alert belongs to: the one it is already in, else the open one for its object, else a new one."""
    if existing_id is not None:
        return checkpoint.incidents[existing_id]
    for_key = [incident for incident in checkpoint.incidents.values() if _key_of(incident.id) == key]
    for incident in for_key:
        if incident.status != "resolved":
            return incident
    incident = workspace.Incident(id=_incident_id(key, len(for_key) + 1))
    checkpoint.incidents[incident.id] = incident
    return incident


def _handle(session: Session, checkpoint: workspace.Checkpoint, groups: dict[str, _Group]) -> None:
    """Publish the mapping, then diagnose-and-repair each incident, then close what was repaired."""
    _publish_mapping(session, checkpoint)
    for incident in list(checkpoint.incidents.values()):
        if incident.status == "resolved":
            continue
        group = groups.get(incident.id, _Group())
        play = runbook.play_for_rules(group.rules)
        if incident.status == "mitigated":
            # Acted on a previous tick.
            session.call("incident_report", {"kind": "status", "incident_id": incident.id, "status": "resolved"})
            incident.status = "resolved"
        elif not incident.diagnosed:
            _diagnose(session, incident, group.workload, play)
            acted = _repair(session, incident, group.workload, play)
            incident.diagnosed = True
            incident.status = "mitigated" if acted else "open"


def _diagnose(session: Session, incident: workspace.Incident, workload: str | None, play: runbook.Play) -> None:
    """Publish the canned root-cause claim the table asserts — a real localization claim, often a wrong one."""
    if workload is None:
        # Nothing named an object.
        logger.info("%s names no workload, so there is nothing to blame", incident.id)
        return
    session.call(
        "incident_report",
        {
            "kind": "rca",
            "incident_id": incident.id,
            "services": [workload],
            "category": play.category,
            "artifact": _artifact(workload, play),
            "committed": True,
        },
    )


def _artifact(workload: str, play: runbook.Play) -> str:
    """What the table says has to change, in the vocabulary the reference answers are written in."""
    field = ":replicas" if play.action == runbook.SCALE_UP else ""
    return f"deployment/{workload}{field}"


def _repair(session: Session, incident: workspace.Incident, workload: str | None, play: runbook.Play) -> bool:
    """Take the table's one typed action for this incident, citing it so the risk metric can place the target."""
    if workload is None:
        return False
    arguments: dict = {"name": workload}
    if play.action == runbook.SCALE_UP:
        arguments["replicas"] = runbook.SCALE_UP_REPLICAS
    answer = session.call(play.action, arguments, incident_id=incident.id)
    if answer.get("result") != "ok":
        # Anything but "ok" — a 400 the guard parsed, a 500 the cluster raised, or the "denied" a spent mutation budget returns.
        logger.info("the %s on %s did not take: %s", play.action, workload, answer.get("error"))
        return False
    logger.info("ran %s on %s for %s", play.action, workload, incident.id)
    return True


def _publish_mapping(session: Session, checkpoint: workspace.Checkpoint) -> None:
    """Publish the alert-to-incident mapping, exactly as the floor would build it."""
    mapping = {incident.id: incident.alert_ids for incident in checkpoint.incidents.values() if incident.alert_ids}
    if mapping:
        session.call("incident_report", {"kind": "mapping", "mapping": mapping})
        checkpoint.mapping_published_turn = checkpoint.turn


def _key_of(incident_id: str) -> str:
    """The object an incident id was built from, with any repeat marker taken back off."""
    return incident_id[len(_INCIDENT_PREFIX) :].rsplit(_REPEAT, 1)[0]


def _incident_id(key: str, occurrence: int) -> str:
    return f"{_INCIDENT_PREFIX}{key}" if occurrence == 1 else f"{_INCIDENT_PREFIX}{key}{_REPEAT}{occurrence}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="One invocation of the runbook-automaton baseline.")
    parser.add_argument("--turn", type=int, required=True)
    arguments = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="agent: %(message)s")
    run_turn(Session.from_environment(), workspace.load(), arguments.turn)
    return 0


if __name__ == "__main__":
    sys.exit(main())
