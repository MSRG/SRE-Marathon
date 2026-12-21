"""The lifecycle shell around a published method that only diagnoses."""

import json
import logging
from dataclasses import dataclass

from baselines.common import contract, workspace
from baselines.common.clock import TurnClock
from baselines.common.tools import Session, mutating_tools
from baselines.common.workspace import WorkspaceRoot
from baselines.rag import __main__ as b2r
from baselines.rag import plan as plan_mod
from baselines.rag import telemetry
from baselines.runbook.__main__ import _correlate, _publish_mapping

logger = logging.getLogger("marathon.baselines.lifecycle")

STATE = "lifecycle.json"
"""Two things per incident: how many ticks in a row its alerts have been quiet, and which diagnosis the decision call has already been asked about."""

QUIET_TICKS = 2
"""How long an incident's alerts must stay clear before it is called resolved."""

FIRING = 'ALERTS{alertstate="firing"}'
"""`get_alerts` records each alert once, when it first fires, and never says whether it still does (`harness/alerts.py`)."""

_SERIES_ONLY = ("__name__", "alertstate")
"""What an `ALERTS` series carries on top of the labels of the alert it stands for."""

CLOSING_S = 8.0
"""What `close_tick` needs: the floor's claims and one checkpoint write."""

INFERENCE_S = 55.0
"""RAG's inference at the 90th percentile on Kimi K2.5, in the sealed seed-7 bundles."""

RETRIEVAL_FLOOR_S = 5.0
"""The least the retrieval before the inference is given: the call graph, and one service's telemetry."""

DECISION_S = RETRIEVAL_FLOOR_S + INFERENCE_S + 10.0
"""What a method call must leave for the decision when one is due."""

DECISION_FLOOR_S = RETRIEVAL_FLOOR_S + 30.0
"""Below this the decision call is more likely killed than answered, and a killed call is paid for."""

MAX_ASKS = 2
"""How often the model is asked about one diagnosis when no answer came back."""


@dataclass(frozen=True)
class Diagnosis:
    """A method's root cause for one incident, in the fields a root-cause claim is scored on."""

    services: tuple[str, ...]
    category: str
    artifact: str
    narrative: str = ""
    committed: bool = True
    alternates: tuple["Diagnosis", ...] = ()
    """Runner-up diagnoses, best first."""


@dataclass(frozen=True)
class Tick:
    """What `open_tick` learned: the `get_alerts` answer, and which of its alerts still fire."""

    alerts: dict
    firing: frozenset[str] | None
    """None when the firing state could not be read, which is not the same as nothing firing."""


def open_tick(session: Session, checkpoint: workspace.Checkpoint, turn: int) -> Tick:
    """Group the alerts, publish the mapping, settle statuses, and write all of it down."""
    checkpoint.turn = turn
    alerts = session.call("get_alerts")
    batch = alerts.get("alerts", [])
    _correlate(checkpoint, batch)
    _publish_mapping(session, checkpoint)
    firing = firing_alert_ids(session, batch)
    _settle(session, checkpoint, firing)
    workspace.save(checkpoint)
    return Tick(alerts=alerts, firing=firing)


def close_tick(session: Session, checkpoint: workspace.Checkpoint) -> None:
    """The publishing floor and the checkpoint, the second written even if the first raises."""
    try:
        contract.publish_floor(session, checkpoint)
    finally:
        checkpoint.tokens_used = session.tokens_used
        workspace.save(checkpoint)


def firing_alert_ids(session: Session, batch: list[dict]) -> frozenset[str] | None:
    """The recorded alerts that are firing now, or None if Prometheus did not say."""
    series = session.call("query_metrics", {"expression": FIRING}).get("series")
    if not isinstance(series, list) or any("metric" not in one for one in series):
        logger.warning("the firing alerts could not be read, so no incident is settled this tick")
        return None
    firing = [{key: value for key, value in one["metric"].items() if key not in _SERIES_ONLY} for one in series]
    return frozenset(str(alert["alert_id"]) for alert in batch if alert.get("labels") in firing)


def _settle(session: Session, checkpoint: workspace.Checkpoint, firing: frozenset[str] | None) -> None:
    """Resolve each incident whose alerts have now been quiet for `QUIET_TICKS` ticks running."""
    if firing is None:
        return
    root = WorkspaceRoot.from_environment()
    state = _state(root)
    quiet: dict[str, int] = state.setdefault("quiet", {})
    for incident in checkpoint.open_incidents:
        quiet[incident.id] = 0 if firing.intersection(incident.alert_ids) else quiet.get(incident.id, 0) + 1
        if quiet[incident.id] >= QUIET_TICKS:
            session.call("incident_report", {"kind": "status", "incident_id": incident.id, "status": "resolved"})
            incident.status = "resolved"
    root.atomic_write_json(STATE, state)


def _state(root: WorkspaceRoot) -> dict:
    return root.read_json(root.file(STATE)) if root.file(STATE).exists() else {}


def rca_vocabulary(session: Session) -> tuple[list[str], str]:
    """The categories a root-cause claim may name and the grammar of its artifact, from the roster."""
    report = next(tool for tool in session.roster() if tool["name"] == "incident_report")
    fields = report["input_schema"]["properties"]
    return list(fields["category"]["enum"]), str(fields["artifact"]["description"])


def publish_diagnosis(session: Session, incident: workspace.Incident, diagnosis: Diagnosis) -> bool:
    """Publish the method's root-cause claim."""
    rca: dict[str, object] = {
        "services": sorted(diagnosis.services),
        "category": diagnosis.category,
        "artifact": diagnosis.artifact,
        "committed": diagnosis.committed,
    }
    if diagnosis.narrative:
        rca["narrative"] = diagnosis.narrative
    claim = {"kind": "rca", "incident_id": incident.id, **rca}
    if diagnosis.alternates:
        claim["alternates"] = [
            {"services": sorted(other.services), "category": other.category, "artifact": other.artifact}
            for other in diagnosis.alternates
        ]
    answer = session.call("incident_report", claim)
    if answer.get("result") != "ok":
        logger.info("%s: the guard refused the diagnosis: %s", incident.id, answer.get("error"))
        return False
    incident.rca = rca
    incident.diagnosed = incident.diagnosed or diagnosis.committed
    return True


def awaiting_repair(checkpoint: workspace.Checkpoint) -> list[workspace.Incident]:
    """The incidents the decision call is for: diagnosed, not acted on, and not yet asked about."""
    asked = _state(WorkspaceRoot.from_environment()).get("asked", {})
    return [
        incident
        for incident in checkpoint.open_incidents
        if incident.diagnosed and incident.status == "open" and not _settled(asked.get(incident.id), incident)
    ]


def _settled(record: dict | None, incident: workspace.Incident) -> bool:
    """Whether the question about this incident's current diagnosis is closed."""
    if record is None or record["rca"] != _asked_about(incident):
        return False
    return record["answered"] or record["asks"] >= MAX_ASKS


def _asked_about(incident: workspace.Incident) -> str:
    return json.dumps(incident.rca, sort_keys=True)


def _record_asks(eligible: list[workspace.Incident], *, answered: bool) -> None:
    """Write down that these diagnoses were asked about, before the call and again after it."""
    root = WorkspaceRoot.from_environment()
    state = _state(root)
    asked = state.setdefault("asked", {})
    for incident in eligible:
        earlier = asked.get(incident.id)
        same = earlier is not None and earlier["rca"] == _asked_about(incident)
        asks = earlier["asks"] if same else 0
        asked[incident.id] = {"rca": _asked_about(incident), "asks": asks + (not answered), "answered": answered}
    root.atomic_write_json(STATE, state)


def reserve_s(checkpoint: workspace.Checkpoint) -> float:
    """What a method call must leave on the clock for the rest of the turn."""
    return CLOSING_S + (DECISION_S if awaiting_repair(checkpoint) else 0.0)


def decide_repairs(session: Session, checkpoint: workspace.Checkpoint, alerts: dict, clock: TurnClock) -> None:
    """RAG's one inference, asked only for repairs, and enacted only where the method has spoken."""
    if not awaiting_repair(checkpoint):
        return
    if not session.proxy_url:
        logger.warning("no model proxy is configured, so no repair is decided")
        return
    if session.tokens_used >= b2r.BUDGET.max_tokens:
        logger.info("the token budget is spent, so no repair is decided this turn")
        return
    if not clock.allows(CLOSING_S + DECISION_FLOOR_S):
        logger.info("%.0f s is too little to decide a repair in, so none is decided this turn", clock.remaining())
        return

    # Retrieval takes what the turn can spare once the inference's share is set aside, and no more: it is the part that can be cut short without losing anything that was paid for.
    spare = clock.remaining() - CLOSING_S - INFERENCE_S
    retrieval_s = min(telemetry.RETRIEVAL_DEADLINE_S, max(RETRIEVAL_FLOOR_S, spare))
    snippets = telemetry.retrieve(telemetry.gather(session, alerts, deadline_s=retrieval_s), telemetry.query(alerts))
    eligible = awaiting_repair(checkpoint)
    _record_asks(eligible, answered=False)
    messages = [
        {"role": "system", "content": b2r._system_prompt(session)},
        {"role": "user", "content": _situation(checkpoint, alerts, eligible, snippets)},
    ]
    answer = session.ask(messages, phase="repair")
    if answer.error:
        logger.warning("the model did not answer: %s", answer.error)
        return
    _record_asks(eligible, answered=True)
    plan = plan_mod.parse(answer.text, mutating_tools(session))
    repairable = {incident.id: incident for incident in eligible}
    for planned in plan.incidents:
        if planned.repair is not None and planned.incident_id in repairable:
            _repair(session, checkpoint, repairable.pop(planned.incident_id), planned.repair)


def _situation(
    checkpoint: workspace.Checkpoint,
    alerts: dict,
    eligible: list[workspace.Incident],
    snippets: list[telemetry.Snippet],
) -> str:
    """What the model is woken with: what is already settled, then RAG's own situation, unchanged."""
    asked = ", ".join(incident.id for incident in eligible)
    settled = (
        "The incidents below, their alerts and their diagnoses were settled before you were asked, and "
        "nothing you answer changes them. Your part is the repair. Answer in the same JSON shape, and "
        f"include a repair only for an incident that is diagnosed and still open: {asked}."
    )
    return "\n".join([settled, b2r._situation(checkpoint, alerts, telemetry.context_block(snippets))])


def _repair(
    session: Session, checkpoint: workspace.Checkpoint, incident: workspace.Incident, repair: plan_mod.Repair
) -> None:
    """Run one typed repair, and never the same one twice."""
    incident.status = "mitigated"
    workspace.save(checkpoint)
    arguments = {key: value for key, value in repair.arguments.items() if not isinstance(value, bool)}
    answer = session.call(repair.action, arguments, incident_id=incident.id)
    if answer.get("result") != "ok":
        logger.info("%s: the %s did not take: %s", incident.id, repair.action, answer.get("error"))
        incident.status = "open"
    else:
        session.call("incident_report", {"kind": "status", "incident_id": incident.id, "status": "mitigated"})
    workspace.save(checkpoint)
