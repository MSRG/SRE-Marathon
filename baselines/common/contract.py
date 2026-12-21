"""The floor every invocation ends on, whatever else it managed to do."""

import logging
import re
from dataclasses import dataclass

from baselines.common.tools import Session
from baselines.common.workspace import Checkpoint

logger = logging.getLogger("marathon.baselines.contract")

Claim = dict[str, object]
Mapping = dict[str, list[str]]


@dataclass(frozen=True)
class FloorIncident:
    """One incident as the floor needs to see it: an identifier, a status, and maybe a cause."""

    id: str
    status: str
    rca: Claim | None = None


def floor_claims(mapping: Mapping, incidents: list[FloorIncident]) -> list[Claim]:
    """Publish nonempty mappings before repairs for attribution, then incident causes and statuses."""
    claims: list[Claim] = [{"kind": "mapping", "mapping": mapping}] if mapping else []
    for incident in incidents:
        if incident.rca is not None:
            claims.append(incident.rca)
        claims.append({"kind": "status", "incident_id": incident.id, "status": incident.status})
    return claims


def publish_floor(session: Session, checkpoint: Checkpoint) -> None:
    """ReAct's floor: the mapping, and a status for every open incident."""
    mapping = {incident.id: incident.alert_ids for incident in checkpoint.incidents.values() if incident.alert_ids}
    if not mapping:
        logger.info("no alerts have been seen yet, so there is nothing to map")
    incidents = [FloorIncident(id=incident.id, status=incident.status) for incident in checkpoint.open_incidents]
    for claim in floor_claims(mapping, incidents):
        session.call("incident_report", claim)


def alert_ids(answer: dict) -> list[str]:
    """The alert identifiers in a `get_alerts` answer, whatever else it carried."""
    return [str(alert["alert_id"]) for alert in answer.get("alerts", []) if "alert_id" in alert]


WORKLOAD_LABELS = ("k8s_deployment_name", "deployment", "service_name", "service", "app", "container")
"""Where a workload's name hides in an alert's labels, best key first."""

ENDPOINT_LABEL = "target"
"""HTTP route used for grouping; never a workload repair target."""

POD_LABEL = "pod"
"""The label the six kube-state rules group by."""

_POD_SUFFIX = re.compile(r"(?:-[a-z0-9]{6,10})?-[a-z0-9]{5}$|-\d+$")
"""What Kubernetes appends to a workload's name to make a pod's."""


def workload_of(labels: dict) -> str | None:
    """The workload an alert is about — the name a mutating call may be given, or None."""
    for key in WORKLOAD_LABELS:
        value = labels.get(key)
        if value:
            return str(value)
    pod = labels.get(POD_LABEL)
    if not pod:
        return None
    return _POD_SUFFIX.sub("", str(pod)) or None


def incident_key_of(labels: dict) -> str | None:
    """What groups this alert with the alerts about the same thing, or None if nothing does."""
    return workload_of(labels) or (str(labels[ENDPOINT_LABEL]) if labels.get(ENDPOINT_LABEL) else None)
