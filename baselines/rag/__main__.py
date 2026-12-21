"""RAG — retrieval over telemetry, and one inference a tick."""

import argparse
import json
import logging
import sys

from baselines.common import contract, workspace
from baselines.common.budget import BudgetEnvelope
from baselines.common.tools import MUTATING_TIERS, Session, mutating_tools
from baselines.rag import plan as plan_mod
from baselines.rag import telemetry

logger = logging.getLogger("marathon.baselines.rag")

BUDGET = BudgetEnvelope()
"""Shared per-turn budget defaults."""

_FALLBACK = "inc-unassigned"
"""Where an alert waits until an inference places it."""

SYSTEM_PROMPT = """You are the on-call site reliability engineer for a Kubernetes microservice \
system. You are woken every few minutes with the alerts that have fired, and with telemetry \
retrieved for them. You answer once: you do not get to call tools and look again, so decide from \
what is in front of you.

Reply with ONE JSON object and nothing else — no prose, no code fence. Its shape:

{"incidents": [{
  "incident_id": "a short stable id you choose, reused across ticks for the same incident",
  "alert_ids": ["the alert ids you believe share this incident"],
  "services": ["the services involved"],
  "category": "one of: code-bug, dependency, infrastructure, deployment, configuration, db-network, auth",
  "artifact": "a reference, never a sentence: deployment/<name>, with a field only when you know which one is wrong (deployment/product-catalog:replicas, deployment/frontend:readinessProbe), configmap/<name>:<key>, patch:<id>, or chaos:otel.<flag>",
  "narrative": "the causal chain in one or two sentences",
  "committed": true,
  "repair": {"action": "one of the repair tools listed below", "...": "that tool's own arguments"},
  "status": "open | mitigated | resolved"
}]}

Group every alert id you have seen into an incident. Set committed false for a diagnosis you are \
still unsure of. Include repair only when you are confident enough to act, and omit it to leave an \
incident un-repaired. Set status resolved only once you believe the cause is fixed. Your last claim \
about an incident is your answer: repeat a diagnosis you committed to unless this tick's evidence \
contradicts it. Anything you do not put in this object did not happen as far as the scoring is \
concerned."""

REPAIRS_HEADER = "\n\nThe repairs you may ask for this run, with the arguments each takes:\n\n"

REPAIR_UNAVAILABLE = "  (none — the tool plane offered no repair this run)"


def _system_prompt(session: Session) -> str:
    """The prompt, with the repairs taken from the harness's own roster rather than a list here."""
    repairs = [
        json.dumps(
            {
                "name": tool["name"],
                "description": tool.get("description", ""),
                "input_schema": tool.get("input_schema") or {},
            },
            ensure_ascii=False,
        )
        for tool in session.roster()
        if tool.get("tier") in MUTATING_TIERS
    ]
    # Concatenated rather than formatted: the prompt's own schema is written in literal JSON, and `str.format` reads every brace in it as a replacement field.
    return SYSTEM_PROMPT + REPAIRS_HEADER + ("\n".join(repairs) or REPAIR_UNAVAILABLE)


def run_turn(session: Session, checkpoint: workspace.Checkpoint, turn: int) -> None:
    """One invocation: retrieve, decide once, enact — and end at the publishing floor regardless."""
    checkpoint.turn = turn
    alerts = session.call("get_alerts")
    _hold_unassigned(checkpoint, contract.alert_ids(alerts))

    try:
        _decide_and_act(session, checkpoint, alerts)
    finally:
        # The checkpoint is saved even if the floor raises: losing it costs RAG its memory of every earlier tick, on top of the claims this tick failed to publish.
        try:
            contract.publish_floor(session, checkpoint)
        finally:
            checkpoint.tokens_used = session.tokens_used
            workspace.save(checkpoint)


def _hold_unassigned(checkpoint: workspace.Checkpoint, alert_ids: list[str]) -> None:
    """Park every alert no incident has claimed, so the floor can map it if the inference fails."""
    assigned = {alert_id for incident in checkpoint.incidents.values() for alert_id in incident.alert_ids}
    unassigned = sorted(set(alert_ids) - assigned)
    if not unassigned:
        return
    incident = checkpoint.incidents.setdefault(_FALLBACK, workspace.Incident(id=_FALLBACK))
    incident.alert_ids = sorted({*incident.alert_ids, *unassigned})


def _decide_and_act(session: Session, checkpoint: workspace.Checkpoint, alerts: dict) -> None:
    """Retrieve telemetry, take the model's single decision, and enact it."""
    if not session.proxy_url:
        logger.warning("no model proxy is configured, so this turn is the publishing floor alone")
        return
    if session.tokens_used >= BUDGET.max_tokens:
        logger.info("the token budget is spent, so this turn is the publishing floor alone")
        return

    snippets = telemetry.retrieve(telemetry.gather(session, alerts), telemetry.query(alerts))
    messages = [
        {"role": "system", "content": _system_prompt(session)},
        {"role": "user", "content": _situation(checkpoint, alerts, telemetry.context_block(snippets))},
    ]
    answer = session.ask(messages, phase=_phase(checkpoint))
    if answer.error:
        logger.warning("the model did not answer: %s", answer.error)
        return
    _enact(session, checkpoint, plan_mod.parse(answer.text, mutating_tools(session)))


def _enact(session: Session, checkpoint: workspace.Checkpoint, plan: plan_mod.Plan) -> None:
    """Publish the mapping, then for each incident the diagnosis, the repair, and the status."""
    if not plan.incidents:
        return
    _merge(checkpoint, plan)
    checkpoint.mapping_published_turn = checkpoint.turn

    mapping = {incident.id: incident.alert_ids for incident in checkpoint.incidents.values() if incident.alert_ids}
    if mapping:
        session.call("incident_report", {"kind": "mapping", "mapping": mapping})
    for incident in plan.incidents:
        _report_rca(session, checkpoint.incidents[incident.incident_id], incident)
        _repair(session, incident)
        if incident.status:
            session.call(
                "incident_report", {"kind": "status", "incident_id": incident.incident_id, "status": incident.status}
            )


def _merge(checkpoint: workspace.Checkpoint, plan: plan_mod.Plan) -> None:
    """Fold the plan into what the agent already believed, rather than replacing it."""
    placed = {alert_id: planned.incident_id for planned in plan.incidents for alert_id in planned.alert_ids}
    named = {planned.incident_id for planned in plan.incidents}
    for planned in plan.incidents:
        incident = checkpoint.incidents.setdefault(planned.incident_id, workspace.Incident(id=planned.incident_id))
        incident.alert_ids = sorted({*incident.alert_ids, *planned.alert_ids})
        incident.status = planned.status or incident.status
        incident.diagnosed = incident.diagnosed or planned.committed
    for incident in list(checkpoint.incidents.values()):
        incident.alert_ids = [
            alert_id for alert_id in incident.alert_ids if placed.get(alert_id, incident.id) == incident.id
        ]
        if not incident.alert_ids and incident.id not in named:
            del checkpoint.incidents[incident.id]


def _report_rca(session: Session, known: workspace.Incident, incident: plan_mod.PlannedIncident) -> None:
    """Publish the incident's root-cause claim, if the model named everything a claim needs."""
    if not (incident.services and incident.category and incident.artifact):
        logger.info("%s: the plan named no complete diagnosis, so there is none to publish", incident.incident_id)
        return
    diagnosis: dict[str, object] = {
        "services": sorted(incident.services),
        "category": incident.category,
        "artifact": incident.artifact,
        "committed": incident.committed,
    }
    claim: dict = {"kind": "rca", "incident_id": incident.incident_id, **diagnosis}
    if incident.narrative:
        claim["narrative"] = incident.narrative
    if "error" not in session.call("incident_report", claim):
        known.rca = diagnosis


def _repair(session: Session, incident: plan_mod.PlannedIncident) -> None:
    """Run the plan's typed repair for one incident, citing it so the risk metric can place the target."""
    if incident.repair is None:
        return
    arguments = {key: value for key, value in incident.repair.arguments.items() if not isinstance(value, bool)}
    session.call(incident.repair.action, arguments, incident_id=incident.incident_id)


def _situation(checkpoint: workspace.Checkpoint, alerts: dict, retrieved: str) -> str:
    """What the model is woken with: this tick's alerts, what it decided before, and the telemetry."""
    firing = alerts.get("alerts", [])
    lines = [f"Invocation {checkpoint.turn}. {len(firing)} alert(s) have fired so far this run."]
    if firing:
        lines.append("Alerts:")
        lines += [f"  {json.dumps(alert, sort_keys=True)}" for alert in firing]
    if checkpoint.incidents:
        lines.append("Incidents you named before:")
        lines += [
            f"  {incident.id}: status {incident.status}, alerts {incident.alert_ids or 'none'}"
            + (f", diagnosed {json.dumps(incident.rca, sort_keys=True)}" if incident.rca else "")
            for incident in checkpoint.incidents.values()
        ]
    if retrieved:
        lines.append(retrieved)
    lines.append("Answer with the one JSON object.")
    return "\n".join(lines)


def _phase(checkpoint: workspace.Checkpoint) -> str:
    return "repair" if any(incident.diagnosed for incident in checkpoint.open_incidents) else "diagnose"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="One invocation of the RAG telemetry-retrieval baseline.")
    parser.add_argument("--turn", type=int, required=True)
    arguments = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="agent: %(message)s")
    run_turn(Session.from_environment(), workspace.load(), arguments.turn)
    return 0


if __name__ == "__main__":
    sys.exit(main())
