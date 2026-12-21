"""Keep alert correlation with runbook (--rules-only) or model-driven repairs."""

import argparse
import json
import logging
import sys
from dataclasses import replace

from baselines.common import contract, workspace
from baselines.common.tools import Session, mutating_tools
from baselines.keep_agent import translate
from baselines.keep_agent.correlator import Correlator, KeepIncident
from baselines.rag import __main__ as b2r
from baselines.rag import plan as plan_mod
from baselines.rag import telemetry
from baselines.runbook import runbook
from baselines.runbook.__main__ import _artifact

logger = logging.getLogger("marathon.baselines.keep_agent")


def run_turn(
    session: Session,
    checkpoint: workspace.Checkpoint,
    turn: int,
    correlator: Correlator,
    *,
    rules_only: bool,
) -> None:
    """One invocation: give Keep the new alerts, take its incidents, act — and end at the floor."""
    checkpoint.turn = turn
    alerts = session.call("get_alerts")
    keep_incidents = _correlate(correlator, checkpoint, alerts.get("alerts", []))
    _sync(checkpoint, keep_incidents, contract.alert_ids(alerts))

    try:
        _act(session, checkpoint, alerts, keep_incidents, correlator, rules_only=rules_only)
    finally:
        # Save state even if publishing fails.
        try:
            contract.publish_floor(session, checkpoint)
        finally:
            checkpoint.tokens_used = session.tokens_used
            workspace.save(checkpoint)


def _correlate(correlator: Correlator, checkpoint: workspace.Checkpoint, batch: list[dict]) -> list[KeepIncident]:
    """Ingest unseen alerts; preserve checkpoint state if Keep fails."""
    held = {alert_id for incident in checkpoint.incidents.values() for alert_id in incident.alert_ids}
    fresh = [alert for alert in batch if alert.get("alert_id") and str(alert["alert_id"]) not in held]
    try:
        correlator.ingest([translate.to_keep_event(alert) for alert in fresh])
        return correlator.incidents()
    except Exception as exc:
        logger.warning("Keep did not answer, so this tick adds no correlation of its own: %s", exc)
        return []


def _sync(checkpoint: workspace.Checkpoint, keep_incidents: list[KeepIncident], alert_ids: list[str]) -> None:
    """Apply Keep placements while preserving incident status and diagnosis."""
    placements = translate.mapping_from(keep_incidents, {})
    for incident_id, held in placements.items():
        incident = checkpoint.incidents.setdefault(incident_id, workspace.Incident(id=incident_id))
        incident.alert_ids = held
    owned = {alert_id for held in placements.values() for alert_id in held}
    for incident in list(checkpoint.incidents.values()):
        if incident.id in placements:
            continue
        incident.alert_ids = [alert_id for alert_id in incident.alert_ids if alert_id not in owned]
        if not incident.alert_ids:
            del checkpoint.incidents[incident.id]
    _hold_unassigned(checkpoint, alert_ids)


def _hold_unassigned(checkpoint: workspace.Checkpoint, alert_ids: list[str]) -> None:
    """Keep ungrouped alerts in the mapping until the model assigns them."""
    assigned = {alert_id for incident in checkpoint.incidents.values() for alert_id in incident.alert_ids}
    unassigned = sorted(set(alert_ids) - assigned)
    if not unassigned:
        return
    incident = checkpoint.incidents.setdefault(translate.UNASSIGNED, workspace.Incident(id=translate.UNASSIGNED))
    incident.alert_ids = sorted({*incident.alert_ids, *unassigned})


def _act(
    session: Session,
    checkpoint: workspace.Checkpoint,
    alerts: dict,
    keep_incidents: list[KeepIncident],
    correlator: Correlator,
    *,
    rules_only: bool,
) -> None:
    """Publish the mapping before repairs so actions are attributed to their incidents."""
    mapping = _mapping(checkpoint, keep_incidents)
    if mapping:
        session.call("incident_report", {"kind": "mapping", "mapping": mapping})
        checkpoint.mapping_published_turn = checkpoint.turn
    if rules_only:
        _run_runbook(session, checkpoint, alerts, correlator)
    else:
        _run_inference(session, checkpoint, alerts, keep_incidents, correlator, mapping)


def _mapping(checkpoint: workspace.Checkpoint, keep_incidents: list[KeepIncident]) -> dict[str, list[str]]:
    """Combine Keep placements with model-assigned alerts, giving Keep precedence."""
    extra = {incident.id: incident.alert_ids for incident in checkpoint.incidents.values()}
    return translate.mapping_from(keep_incidents, extra)


def _run_runbook(session: Session, checkpoint: workspace.Checkpoint, alerts: dict, correlator: Correlator) -> None:
    """Apply runbook repairs only to incidents grouped by Keep."""
    by_id = {str(alert["alert_id"]): alert for alert in alerts.get("alerts", []) if alert.get("alert_id")}
    for incident in list(checkpoint.incidents.values()):
        if incident.id == translate.UNASSIGNED or incident.status == "resolved":
            continue
        if incident.status == "mitigated":
            # Runbook mode closes successful repairs on the next tick without rechecking recovery.
            session.call("incident_report", {"kind": "status", "incident_id": incident.id, "status": "resolved"})
            incident.status = "resolved"
            continue
        if incident.diagnosed:
            continue
        held = [by_id[alert_id] for alert_id in incident.alert_ids if alert_id in by_id]
        play = runbook.play_for_rules({str(alert.get("rule_id", "")) for alert in held})
        workload = next(
            (name for name in (contract.workload_of(alert.get("labels") or {}) for alert in held) if name), None
        )
        acted = _diagnose_and_repair(session, correlator, incident, workload, play)
        incident.diagnosed = True
        incident.status = "mitigated" if acted else "open"


def _diagnose_and_repair(
    session: Session,
    correlator: Correlator,
    incident: workspace.Incident,
    workload: str | None,
    play: runbook.Play,
) -> bool:
    """Publish the table's canned claim and dispatch its one repair."""
    if workload is None:
        logger.info("%s names no workload, so there is nothing to blame", incident.id)
        return False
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
    arguments: dict = {"name": workload}
    if play.action == runbook.SCALE_UP:
        arguments["replicas"] = runbook.SCALE_UP_REPLICAS
    answer = _dispatch(correlator, play.action, arguments, incident.id)
    if answer.get("result") != "ok":
        logger.info("the %s on %s did not take: %s", play.action, workload, answer.get("error"))
        return False
    logger.info("dispatched %s on %s for %s", play.action, workload, incident.id)
    return True


def _run_inference(
    session: Session,
    checkpoint: workspace.Checkpoint,
    alerts: dict,
    keep_incidents: list[KeepIncident],
    correlator: Correlator,
    published: dict[str, list[str]],
) -> None:
    """Use RAG retrieval and planning with Keep placements fixed."""
    if not session.proxy_url:
        logger.warning("no model proxy is configured, so this turn is the publishing floor alone")
        return
    if session.tokens_used >= b2r.BUDGET.max_tokens:
        logger.info("the token budget is spent, so this turn is the publishing floor alone")
        return

    snippets = telemetry.retrieve(telemetry.gather(session, alerts), telemetry.query(alerts))
    messages = [
        {"role": "system", "content": b2r._system_prompt(session)},
        {"role": "user", "content": _situation(checkpoint, alerts, keep_incidents, snippets)},
    ]
    answer = session.ask(messages, phase=b2r._phase(checkpoint))
    if answer.error:
        logger.warning("the model did not answer: %s", answer.error)
        return

    plan = _keep_owns(plan_mod.parse(answer.text, mutating_tools(session)), keep_incidents)
    if not plan.incidents:
        return
    b2r._merge(checkpoint, plan)
    _republish(session, checkpoint, keep_incidents, published)
    for planned in plan.incidents:
        known = checkpoint.incidents[planned.incident_id]
        b2r._report_rca(session, known, planned)
        attempt = _repair(correlator, planned, checkpoint.turn)
        status = planned.status
        if attempt is not None:
            known.repair_attempt = attempt
            if attempt["result"] != "ok":
                # _merge already copied the proposed status; undo it before the publishing floor.
                known.status = "open"
                status = "open"
        if status:
            session.call("incident_report", {"kind": "status", "incident_id": planned.incident_id, "status": status})


def _keep_owns(plan: plan_mod.Plan, keep_incidents: list[KeepIncident]) -> plan_mod.Plan:
    """Prevent the model from moving alerts already grouped by Keep."""
    owner = {
        alert_id: incident_id
        for incident_id, held in translate.mapping_from(keep_incidents, {}).items()
        for alert_id in held
    }
    incidents = []
    for planned in plan.incidents:
        kept = [
            alert_id
            for alert_id in planned.alert_ids
            if owner.get(alert_id, planned.incident_id) == planned.incident_id
        ]
        moved = sorted(set(planned.alert_ids) - set(kept))
        if moved:
            logger.info("%s: Keep holds %s, so the plan does not move them", planned.incident_id, ", ".join(moved))
        incidents.append(replace(planned, alert_ids=kept))
    return plan_mod.Plan(incidents=incidents)


def _republish(
    session: Session,
    checkpoint: workspace.Checkpoint,
    keep_incidents: list[KeepIncident],
    published: dict[str, list[str]],
) -> None:
    """Publish changed mappings before executing repairs."""
    mapping = _mapping(checkpoint, keep_incidents)
    if mapping and mapping != published:
        session.call("incident_report", {"kind": "mapping", "mapping": mapping})


def _repair(correlator: Correlator, planned: plan_mod.PlannedIncident, turn: int) -> dict[str, object] | None:
    """Dispatch once and retain execution feedback without copying large tool output."""
    if planned.repair is None:
        return None
    arguments = {key: value for key, value in planned.repair.arguments.items() if not isinstance(value, bool)}
    answer = _dispatch(correlator, planned.repair.action, arguments, planned.incident_id)
    return {
        "turn": turn,
        "tool": planned.repair.action,
        "arguments": arguments,
        "result": answer.get("result", "unknown"),
        "error": answer.get("error"),
    }


def _situation(
    checkpoint: workspace.Checkpoint,
    alerts: dict,
    keep_incidents: list[KeepIncident],
    snippets: list[telemetry.Snippet],
) -> str:
    """What the model is woken with: Keep's grouping, then RAG's own situation, unchanged."""
    lines = [
        "Keep grouped the alerts into these incidents. Keep's grouping is fixed: an alert listed "
        "here stays in the incident it is listed under, whatever you answer."
    ]
    lines += [
        f"  {translate.incident_id_of(incident.number)}: {sorted(incident.alert_ids)}" for incident in keep_incidents
    ]
    if not keep_incidents:
        lines.append("  (none yet — no rule has grouped any of these alerts)")
    attempts = {
        incident.id: incident.repair_attempt
        for incident in checkpoint.incidents.values()
        if incident.repair_attempt is not None
    }
    if attempts:
        lines.append(
            "Latest repair execution results (ok means the tool executed, not that recovery was verified; "
            "a failed action may have partially changed the system):"
        )
        lines.append(json.dumps(attempts, ensure_ascii=False))
    lines.append(b2r._situation(checkpoint, alerts, telemetry.context_block(snippets)))
    return "\n".join(lines)


def _dispatch(correlator: Correlator, action: str, arguments: dict, incident_id: str) -> dict:
    """Return the repair response, or an error if execution cannot be confirmed."""
    try:
        return correlator.dispatch(action, arguments, incident_id)
    except Exception as exc:
        logger.warning("Keep could not dispatch %s for %s: %s", action, incident_id, exc)
        return {"result": "error", "error": str(exc)}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="One invocation of the Keep alert-correlation baseline.")
    parser.add_argument("--turn", type=int, required=True)
    parser.add_argument(
        "--rules-only",
        action="store_true",
        help="take Runbook's canned diagnosis and scripted repair instead of calling the model at all",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="agent: %(message)s")
    session = Session.from_environment()
    from baselines.keep_agent import engine

    correlator = engine.KeepCorrelator.open(workspace.WorkspaceRoot.from_environment(), session.tool_url)
    run_turn(session, workspace.load(), arguments.turn, correlator, rules_only=arguments.rules_only)
    return 0


if __name__ == "__main__":
    sys.exit(main())
