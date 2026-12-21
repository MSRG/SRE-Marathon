"""ReAct — the monolith: one model loop over the tool plane, no subagents, no memory."""

import argparse
import json
import logging
import sys

from baselines.common import contract, workspace
from baselines.common.budget import BudgetEnvelope
from baselines.common.observation import model_result
from baselines.common.tools import Answer, Session, ToolCall

logger = logging.getLogger("marathon.baselines.react")

BUDGET = BudgetEnvelope()
"""Shared per-turn budget defaults."""

MAX_STEPS = 10
"""How many times the loop may go round in one invocation."""

SYSTEM_PROMPT = """You are the on-call site reliability engineer for a Kubernetes microservice \
system. You are woken every few minutes with the alerts that have fired since you were last awake.

Work only from what your tools tell you. You cannot see the deployment history, the change log, or \
anything about how the system was set up, and guessing from the alert names alone is how a wrong \
diagnosis gets published.

You are scored on what you publish through incident_report and on nothing else. Your reasoning, \
your tool calls, and anything you write down for yourself are invisible to the scoring. Publish:

- a mapping, grouping the alert ids you have seen into the incidents you believe are behind them;
- an rca for each incident once you can name the services involved, the root-cause category, and \
the artifact that has to change — set committed to true when you mean it as your answer, and false \
when it is a hypothesis you are still testing. The category is one of exactly seven values, listed \
in the tool's schema, and anything else is refused. The artifact is a reference, never a sentence: \
deployment/<name>, with a field only when you know which one is wrong \
(deployment/product-catalog:replicas), configmap/<name>:<key>, patch:<id>, or chaos:otel.<flag>; \
the tool's schema lists the forms. You may also publish ranked alternates; they are recorded with \
the claim, but only the committed diagnosis is scored;
- a status for each incident: open, mitigated once the symptom is gone, resolved once you believe \
the cause is fixed.

For RCA services, name root-cause services only; describe affected downstream services in narrative.
Keep the accepted committed diagnosis unless new causal evidence warrants changing it. New alerts
alone do not justify broadening the root-cause services. Cite only artifacts actually discovered;
do not invent a patch id. Publish hypotheses as committed=false.

A successful repair tool or Ready Pod does not prove recovery. After a repair, verify the original
failing operation using read tools, repeat the relevant check, and check for regressions. Publish
mitigated when symptoms disappear but the cause is not yet confirmed fixed. Publish resolved only
when you have evidence the cause is fixed and the original operation has recovered; use the same
incident_id as the repair. A failed or inconclusive check means keep investigating. On a snapshot
capture error, resolve the evidence problem and retry the declaration. Alerts are cumulative;
historical alerts alone do not prove the repaired operation is still failing.

Repairing matters more than explaining. When you are confident enough to act, act: a mutating tool \
needs the incident_id of the incident you are acting for, and the incident has to appear in a \
mapping you have already published or the action will be judged out of scope.

Be brief. Nobody reads your prose; the benchmark reads your claims."""


def run_turn(session: Session, checkpoint: workspace.Checkpoint, turn: int) -> None:
    """One invocation."""
    checkpoint.turn = turn
    alerts = session.call("get_alerts")
    # The batch is every alert of the run so far (harness/alerts.py), not this tick's.
    assigned = checkpoint.assigned_alert_ids()
    new = [alert_id for alert_id in contract.alert_ids(alerts) if alert_id not in assigned]
    if new:
        checkpoint.incident_for(new)

    try:
        _react(session, checkpoint, alerts, new)
    finally:
        # The floor runs even if the loop raised.
        contract.publish_floor(session, checkpoint)
        checkpoint.tokens_used = session.tokens_used
        workspace.save(checkpoint)


def _react(session: Session, checkpoint: workspace.Checkpoint, alerts: dict, new: list[str]) -> None:
    """Ask, act, repeat."""
    if not session.proxy_url:
        logger.warning("no model proxy is configured, so this turn is the publishing floor alone")
        return

    tools = session.tool_schemas()
    messages: list[dict] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": _situation(checkpoint, alerts, new)},
    ]

    for step in range(MAX_STEPS):
        if session.tokens_used >= BUDGET.max_tokens:
            logger.info("the token budget is spent after %d steps; winding down", step)
            return
        # The dollar row is the harness's, not this agent's: `agent.dollar_budget` in the episode config is what the proxy enforces, and it reports what is left on every answer.
        if session.dollars_remaining is not None and session.dollars_remaining <= 0:
            logger.info("the dollar budget is spent after %d steps; winding down", step)
            return
        answer = session.ask(messages, phase=_phase(checkpoint), tools=tools)
        if answer.error:
            logger.warning("the model did not answer: %s", answer.error)
            return
        messages.append(_assistant_turn(answer))
        if not answer.tool_calls:
            logger.info("the model stopped asking for tools after %d steps", step + 1)
            return
        for call in answer.tool_calls:
            messages.append(_result_turn(call, _execute(session, checkpoint, call)))

    logger.info("the step limit was reached; winding down")


def _execute(session: Session, checkpoint: workspace.Checkpoint, call: ToolCall) -> dict:
    """Run one tool call the model asked for, and note what it means for the checkpoint."""
    arguments = dict(call.arguments)
    incident_id = str(arguments.get("incident_id", "") or "")
    answer = session.call(call.name, arguments, incident_id=incident_id or None)
    if call.name == "incident_report" and answer.get("result") == "ok":
        _note_claim(checkpoint, arguments)
    incident = checkpoint.incidents.get(incident_id)
    if incident and call.name in (
        "submit_patch",
        "rollback",
        "restart_pod",
        "update_config",
        "set_feature_flag",
        "scale_deployment",
        "restore_deployment_field",
        "restore_rollout_strategy",
        "recreate_service",
        "delete_network_policy",
        "stop_managed_job",
        "restore_load_generator",
        "restore_managed_admission",
        "restore_cluster_dns",
        "restore_admission_policy",
        "restore_cleanup_controller_access",
        "restore_shared_valkey_auth",
        "clear_managed_valkey_keys",
        "restore_managed_toleration",
        "restore_managed_priority",
        "remove_managed_limit_range",
        "remove_managed_frontend_claim",
        "update_dns_rule",
        "restore_rbac_rule",
        "create_gateway_configmap",
        "set_statefulset_zone",
    ):
        incident.repair_attempt = {
            "turn": checkpoint.turn,
            "tool": call.name,
            "arguments": arguments,
            "result": answer.get("result"),
            "error": answer.get("error"),
            "image": answer.get("image"),
            "patch_id": answer.get("patch_id"),
        }
        incident.verification.clear()
    elif call.name in (
        "get_alerts",
        "query_metrics",
        "query_logs",
        "query_traces",
        "get_topology",
        "search_logs",
        "kubectl_list",
        "kubectl_get",
        "kubectl_describe",
        "list_source_files",
        "code_search",
        "read_file",
        "check_product",
        "get_repair_evidence",
    ):
        # Reads often have no incident citation. Retain observations without claiming they prove recovery.
        for known in checkpoint.open_incidents:
            if not incident_id or known.id == incident_id:
                known.verification = (
                    known.verification
                    + [
                        {
                            "turn": checkpoint.turn,
                            "tool": call.name,
                            "arguments": arguments,
                            "observation": model_result(call.name, answer, limit=1600),
                        }
                    ]
                )[-4:]
    return answer


def _note_claim(checkpoint: workspace.Checkpoint, arguments: dict) -> None:
    """Keep the checkpoint's own picture in step with what the model published."""
    kind = arguments.get("kind")
    incident_id = str(arguments.get("incident_id", ""))
    incident = checkpoint.incidents.get(incident_id)
    if kind == "mapping":
        checkpoint.mapping_published_turn = checkpoint.turn
        for name, alert_ids in (arguments.get("mapping") or {}).items():
            named = {str(alert) for alert in alert_ids}
            # A move, not a copy: an alert the model names here leaves any other incident, so the checkpoint the floor republishes stays a partition.
            for other in checkpoint.incidents.values():
                if other.id != str(name):
                    other.alert_ids = [alert for alert in other.alert_ids if alert not in named]
            known = checkpoint.incidents.setdefault(str(name), workspace.Incident(id=str(name)))
            known.alert_ids = sorted(set(known.alert_ids) | named)
    elif kind == "rca" and incident:
        if arguments.get("committed", True):
            incident.diagnosed = True
            incident.rca = {
                key: arguments[key]
                for key in ("services", "category", "artifact", "narrative", "committed")
                if key in arguments
            }
    elif kind == "status" and incident:
        incident.status = str(arguments.get("status", incident.status))


def _situation(checkpoint: workspace.Checkpoint, alerts: dict, new: list[str]) -> str:
    """What the agent is woken with: the run's alerts, which of them are new, and what it said."""
    firing = alerts.get("alerts", [])
    lines = [
        f"Invocation {checkpoint.turn}. {len(firing)} alert(s) have fired so far this run, "
        f"{len(new)} of them new since you were last awake" + (f": {', '.join(new)}." if new else ".")
    ]
    if firing:
        lines.append("Alerts:")
        lines += [f"  {json.dumps(alert, sort_keys=True)}" for alert in firing]
    if checkpoint.incidents:
        lines.append("Incidents you have already opened:")
        lines += [
            f"  {incident.id}: status {incident.status}, "
            f"{'diagnosed' if incident.diagnosed else 'not yet diagnosed'}, "
            f"alerts {incident.alert_ids or 'none yet'}"
            for incident in checkpoint.incidents.values()
        ]
        for incident in checkpoint.incidents.values():
            if incident.rca:
                lines.append(f"  {incident.id} committed RCA: {json.dumps(incident.rca, sort_keys=True)}")
            if incident.repair_attempt and incident.status != "resolved":
                lines.append(f"  {incident.id} last repair: {json.dumps(incident.repair_attempt, sort_keys=True)}")
            if incident.verification and incident.status != "resolved":
                lines.append(
                    f"  Recent observations (not a recovery verdict): {json.dumps(incident.verification, sort_keys=True)}"
                )
                lines.append(
                    "  Verify the original failing operation; if the cause is fixed and recovery confirmed, publish resolved."
                )
    lines.append("Investigate, act if you are confident, and publish what you believe.")
    return "\n".join(lines)


def _phase(checkpoint: workspace.Checkpoint) -> str:
    """Which phase of the incident this invocation is spending on, for the metered log."""
    return "repair" if any(incident.diagnosed for incident in checkpoint.open_incidents) else "diagnose"


def _assistant_turn(answer: Answer) -> dict:
    turn: dict = {"role": "assistant", "content": answer.text or None}
    if answer.tool_calls:
        turn["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
            }
            for call in answer.tool_calls
        ]
    return turn


def _result_turn(call: ToolCall, answer: dict) -> dict:
    return {"role": "tool", "tool_call_id": call.id, "content": model_result(call.name, answer)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="One invocation of the ReAct baseline.")
    parser.add_argument("--turn", type=int, required=True)
    arguments = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="agent: %(message)s")
    run_turn(Session.from_environment(), workspace.load(), arguments.turn)
    return 0


if __name__ == "__main__":
    sys.exit(main())
