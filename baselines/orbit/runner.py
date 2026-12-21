"""Crash-safe single-tick ORBIT orchestration."""

from __future__ import annotations

import ast
import hashlib
import json
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from baselines.common.contract import FloorIncident, floor_claims
from baselines.orbit.budget import BudgetExceeded, BudgetLimits, BudgetState
from baselines.orbit.runtime import Agent, AutonomousRunResult
from baselines.orbit.schemas import (
    AgendaTask,
    Incident,
    IncidentStatus,
    JsonObject,
    OrbitState,
    TaskStatus,
    TickInput,
    TickResult,
)
from baselines.orbit.tools import MCPToolCallError
from baselines.orbit.workspace import Workspace

_WORKLOAD_TOOLS = ("scale_deployment", "rollback", "restart_pod")
"""Tools whose artifact is the deployment itself."""


def _artifact_reference(action: JsonObject, service: str | None) -> str | None:
    tool = action.get("tool")
    arguments = action.get("arguments")
    arguments = arguments if isinstance(arguments, dict) else {}
    if tool == "set_feature_flag" and isinstance(arguments.get("flag"), str):
        # The library names a flag culprit ``chaos:otel.<flag>``; the tool takes the bare name.
        return f"chaos:otel.{arguments['flag']}"
    if tool == "update_config":
        name = arguments.get("name") or service
        if not isinstance(name, str) or not name:
            return None
        # Bare again: the libraries name a config culprit by its mechanism (``deployment/cart:flagd-plus-probe-patch``) or by a field, and the alias tables pair each with the bare name, never with another field.
        prefix = "configmap" if arguments.get("kind") == "configmap_key" else "deployment"
        return f"{prefix}/{name}"
    if tool in _WORKLOAD_TOOLS:
        name = arguments.get("name") or service
        return f"deployment/{name}" if isinstance(name, str) and name else None
    return None


RULE_CATEGORY: dict[str, str] = {
    "DeploymentNotReady": "deployment",
    "PodStatusError": "code-bug",
    "PodNotReady": "code-bug",
    "FailedPodsDetected": "code-bug",
    "PodContainerRestarting": "code-bug",
    "PodSchedulingFailure": "infrastructure",
    "PendingPodsDetected": "infrastructure",
    "MessageConsumerLag": "infrastructure",
    "AstronomyShopTelemetryDown": "infrastructure",
    "HighRequestErrorRate": "code-bug",
    "EndpointErrorRate": "code-bug",
    "EndpointErrorRateSensitive": "code-bug",
    "HighRequestLatency": "configuration",
    "ServiceLatencyElevated": "configuration",
    "HighRequestRate": "infrastructure",
}
"""Alert rule name -> the root-cause category a floor claim may name for it."""


_STATUS_CLAIMS = {
    IncidentStatus.RESOLVED: "resolved",
    IncidentStatus.MITIGATED: "mitigated",
}
"""How ORBIT's internal incident status reads as a published status claim."""


def _canonical_digest(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()[:16]


def _signal_id(signal: JsonObject, source: str) -> str:
    for key in ("id", "alert_id", "fingerprint", "report_id"):
        value = signal.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    labels = signal.get("labels")
    if source == "alert" and isinstance(labels, dict) and labels:
        return f"alert-{_canonical_digest(labels)}"
    return f"{source}-{_canonical_digest(signal)}"


def _nested_object(value: Any) -> JsonObject:
    return dict(value) if isinstance(value, dict) else {}


def _first_string(*values: Any) -> str | None:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _priority(signal: JsonObject) -> int:
    raw = signal.get("priority")
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    labels = _nested_object(signal.get("labels"))
    severity = str(signal.get("severity") or labels.get("severity") or "").lower()
    return {"critical": 100, "high": 80, "warning": 50, "medium": 40, "low": 20}.get(severity, 30)


def _healthy_claim(claim: JsonObject, incident_id: str) -> bool:
    if claim.get("incident_id") != incident_id:
        return False
    value = claim.get("validation_state", claim.get("status"))
    return isinstance(value, str) and value.lower() in {"healthy", "validated", "recovered", "resolved", "closed"}


def _rca_claim(action_id: str, action: JsonObject, incident: Incident) -> JsonObject:
    """Build an auditable hypothesis without overstating an unvalidated mutation."""
    validated = incident.validation_state == "validated" and incident.disposition == "recovered"
    action_status = action.get("status")
    confidence = "hypothesis"
    if validated:
        confidence = "supported_by_recovery" if action_status == "succeeded" else "recovery_observed_action_ambiguous"
    evidence_refs: list[JsonObject] = [
        {
            "artifact": "ledger.json",
            "path": f"ledger.actions.{action_id}",
            "status": action.get("status"),
        },
        {
            "artifact": "events.jsonl",
            "event_type": "tool_call_finished",
            "tool": action.get("tool"),
            "arguments": deepcopy(action.get("arguments")),
        },
    ]
    if validated:
        evidence_refs.extend(
            (
                {
                    "artifact": "incidents.json",
                    "incident_id": incident.incident_id,
                    "validation_state": incident.validation_state,
                    "green_observations": incident.green_observations,
                },
                {
                    "artifact": "events.jsonl",
                    "event_type": "tick_finished",
                    "incident_id": incident.incident_id,
                    "claim_status": "recovered",
                },
            )
        )
    return {
        "kind": "rca_claim",
        "action_id": action_id,
        "action_status": action_status,
        "claim": action.get("expected_effect"),
        "confidence": confidence,
        "evidence_refs": evidence_refs,
        "check_after": deepcopy(action.get("check_after")),
    }


def _upsert_rca_claim(
    causal_path: tuple[JsonObject, ...],
    action_id: str,
    action: JsonObject,
    incident: Incident,
) -> tuple[JsonObject, ...]:
    claim = _rca_claim(action_id, action, incident)
    updated = list(causal_path)
    for index, item in enumerate(updated):
        if item.get("kind") == "rca_claim" and item.get("action_id") == action_id:
            # Preserve validation evidence attached after the mutation was executed.
            if "validation" in item:
                claim["validation"] = deepcopy(item["validation"])
            updated[index] = claim
            return tuple(updated)
    updated.append(claim)
    return tuple(updated)


class OrbitRunner:
    """Execute one recoverable ORBIT tick using an already configured Agent."""

    def __init__(
        self,
        *,
        agent: Agent,
        workspace: Workspace,
        budget_limits: BudgetLimits,
        patrol_every_quiet_ticks: int = 3,
    ):
        if patrol_every_quiet_ticks <= 0:
            raise ValueError("patrol_every_quiet_ticks must be greater than zero")
        self.agent = agent
        self.workspace = workspace
        self.budget_limits = budget_limits
        self.patrol_every_quiet_ticks = patrol_every_quiet_ticks

    async def on_tick(self, tick: TickInput) -> TickResult:
        state = self.workspace.initialize()
        if state.last_tick_id == tick.tick_id:
            await self._publish_floor(state, tick.tick_id)
            return TickResult(
                tick_id=tick.tick_id,
                status="duplicate_tick",
                remaining_agenda=state.agenda,
                budget={},
            )

        if self.agent.action_ledger is not None:
            self.agent.action_ledger.recover_incomplete()
        state = self._reconcile_durable_actions(state)
        budget = self._new_budget_state()
        state, mapping = self._merge_tick_input(state, tick)
        state = self._ensure_validation_tasks(state, tick.tick_id)
        self.workspace.save_state(state)
        observations: list[JsonObject] = []
        claims: tuple[JsonObject, ...] = ()
        run_result: AutonomousRunResult | None = None
        status = "healthy"

        try:
            if not state.pending_validation_incident_ids:
                health_observation, discovered_alerts = await self._global_health_check(budget)
                observations.append(health_observation)
                if discovered_alerts:
                    state, discovered_mapping = self._merge_tick_input(
                        state,
                        TickInput(
                            tick_id=tick.tick_id,
                            occurred_at=tick.occurred_at,
                            alerts=discovered_alerts,
                        ),
                    )
                    mapping = self._merge_mapping(mapping, discovered_mapping)
                    self.workspace.save_state(state)

            # binds every repair to the mapping in force when it was attempted.
            await self._publish_mapping(state, tick.tick_id)

            task = self._select_task(state)
            if task is None:
                next_quiet = state.quiet_ticks + 1
                state = replace(state, quiet_ticks=next_quiet)
                status = "idle" if next_quiet >= self.patrol_every_quiet_ticks else "healthy"

            if task is not None:
                state = self._mark_task_started(state, task.task_id)
                self.workspace.save_state(state)
                if budget.degradation_mode == "reflex_only":
                    state, status = await self._run_reflex(state, task, tick, budget)
                else:
                    run_result = await self.agent.solve(
                        task.goal,
                        state=state,
                        budget=budget,
                        initial_observations=observations,
                    )
                    status = run_result.status
                    if run_result.finish is not None:
                        claims = run_result.finish.claims
                    state = self._apply_run_result(state, task, tick, run_result)
        except BudgetExceeded as exc:
            status = "budget_exhausted"
            observations.append({"type": "budget_exhausted", "reason": exc.reason})
        except Exception as exc:
            status = "error"
            observations.append({"type": "runner_error", "error": f"{type(exc).__name__}: {exc}"})
            self.workspace.append_event(
                {
                    "occurred_at": datetime.now(UTC).isoformat(),
                    "event_type": "tick_failed",
                    "tick_id": tick.tick_id,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
        finally:
            open_or_pending = any(incident.status != IncidentStatus.RESOLVED for incident in state.incidents) or bool(
                state.pending_validation_incident_ids
            )
            state = replace(
                state,
                revision=state.revision + 1,
                last_tick_id=tick.tick_id,
                quiet_ticks=0 if open_or_pending else state.quiet_ticks,
            )
            await self._publish_floor(state, tick.tick_id)
            self._record_learning(state, tick, status)
            self._save_run_budget(budget)
            self.workspace.save_state(state)

        result = TickResult(
            tick_id=tick.tick_id,
            status=status,
            mapping=mapping,
            claims=claims,
            remaining_agenda=state.agenda,
            budget=budget.to_dict(),
        )
        self.workspace.append_event(
            {
                "occurred_at": datetime.now(UTC).isoformat(),
                "event_type": "tick_finished",
                "tick_id": tick.tick_id,
                "status": status,
                "revision": state.revision,
                "mapping": list(mapping),
                "claims": list(claims),
                "remaining_agenda": [task.to_dict() for task in state.agenda],
                "budget": budget.to_dict(),
            }
        )
        return result

    def _new_budget_state(self) -> BudgetState:
        persisted = self.workspace.load_ledger().get("run_budget", {})
        if not isinstance(persisted, dict):
            persisted = {}
        dollars_spent = persisted.get("dollars_spent", 0.0)
        dollars_metered = persisted.get("dollars_metered", False)
        return BudgetState(
            self.budget_limits,
            dollars_spent=float(dollars_spent) if isinstance(dollars_spent, (int, float)) else 0.0,
            dollars_metered=bool(dollars_metered),
        )

    def _save_run_budget(self, budget: BudgetState) -> None:
        ledger = self.workspace.load_ledger()
        ledger["run_budget"] = {
            "dollars_spent": budget.dollars_spent,
            "dollars_metered": budget.dollars_metered,
        }
        self.workspace.save_ledger(ledger)

    async def _run_reflex(
        self,
        state: OrbitState,
        task: AgendaTask,
        tick: TickInput,
        budget: BudgetState,
    ) -> tuple[OrbitState, str]:
        learning = self.agent.learning_store
        incident = next((item for item in state.incidents if item.incident_id == task.incident_id), None)
        if learning is None or incident is None:
            return state, "reflex_no_match"
        recipe = learning.reflex_recipe(service=incident.service, fault_family=incident.fault_family)
        if recipe is None:
            return state, "reflex_no_match"
        tool = recipe.get("tool")
        arguments = recipe.get("arguments")
        if not isinstance(tool, str) or not isinstance(arguments, dict):
            return state, "reflex_no_match"
        from baselines.orbit.schemas import ToolDecision

        decision = ToolDecision(
            task_id=task.task_id,
            incident_id=incident.incident_id,
            tool=tool,
            arguments=dict(arguments),
            expected_effect=str(recipe.get("expected_effect", "repeat a previously validated recovery")),
            check_after=dict(recipe.get("check_after")) if isinstance(recipe.get("check_after"), dict) else {},
        )
        policy = self.agent.policy_guard.check(decision)
        if not policy.mutating or self.agent.action_ledger is None:
            return state, "reflex_no_match"
        # The reflex floor is allowed precisely at dollar exhaustion; the mutation and wall-clock limits still apply, so check those without the triage/reflex model-work restriction.
        if budget.deadline_status != "active" or budget.mutations >= budget.limits.max_mutations:
            return state, "reflex_budget_exhausted"
        try:
            action_id = self.agent.action_ledger.reserve(decision)
        except Exception:
            return state, "reflex_duplicate"
        budget.tool_calls += 1
        budget.mutations += 1
        call_arguments = dict(arguments)
        if tool in {"scale_deployment", "rollback"}:
            call_arguments.setdefault("incident_id", incident.incident_id)
        try:
            result = await self.agent.call_tool(tool, call_arguments)
        except Exception as exc:
            self.agent.action_ledger.complete(action_id, "ambiguous", error=str(exc))
            return state, "reflex_ambiguous"
        failed = bool(getattr(result, "is_error", False))
        self.agent.action_ledger.complete(action_id, "failed" if failed else "succeeded")
        if failed:
            return state, "reflex_failed"
        updated = replace(
            incident,
            status=IncidentStatus.VALIDATING,
            remediation_program=(
                *incident.remediation_program,
                {
                    "action_id": action_id,
                    "tool": tool,
                    "arguments": dict(arguments),
                    "status": "succeeded",
                    "reflex": True,
                },
            ),
            validation_state="pending",
        )
        incidents = tuple(updated if item.incident_id == incident.incident_id else item for item in state.incidents)
        return (
            self._ensure_validation_tasks(
                replace(
                    state,
                    incidents=incidents,
                    pending_validation_incident_ids=tuple(
                        sorted(set(state.pending_validation_incident_ids) | {incident.incident_id})
                    ),
                ),
                tick.tick_id,
            ),
            "reflex_executed",
        )

    def _record_learning(self, state: OrbitState, tick: TickInput, status: str) -> None:
        learning = self.agent.learning_store
        if learning is None:
            return
        learning.record_episode(
            {
                "tick_id": tick.tick_id,
                "status": status,
                "incidents": [
                    {
                        "incident_id": incident.incident_id,
                        "service": incident.service,
                        "fault_family": incident.fault_family,
                        "status": incident.status.value,
                        "validation_state": incident.validation_state,
                    }
                    for incident in state.incidents
                ],
            }
        )
        ledger_actions = self.workspace.load_ledger().get("actions", {})
        if not isinstance(ledger_actions, dict):
            return
        for incident in state.incidents:
            if incident.validation_state != "validated":
                continue
            for remediation in incident.remediation_program:
                action_id = remediation.get("action_id")
                action = ledger_actions.get(action_id) if isinstance(action_id, str) else None
                if not isinstance(action, dict) or action.get("status") != "succeeded":
                    continue
                learning.promote_recipe(
                    {
                        "recipe_id": action_id,
                        "validated": True,
                        "service": incident.service,
                        "fault_family": incident.fault_family,
                        "action": {
                            "tool": action.get("tool"),
                            "arguments": action.get("arguments", {}),
                            "expected_effect": action.get("expected_effect"),
                            "check_after": action.get("check_after"),
                        },
                    }
                )

    async def _publish_mapping(self, state: OrbitState, tick_id: str) -> None:
        for claim in floor_claims(self._scored_mapping(state), []):
            await self._publish_claim(claim, tick_id)

    async def _publish_floor(self, state: OrbitState, tick_id: str) -> None:
        """Publish scorer-visible claims even when model work failed or spent its budget."""
        for claim in floor_claims(self._scored_mapping(state), self._floor_incidents(state)):
            await self._publish_claim(claim, tick_id)

    def _floor_incidents(self, state: OrbitState) -> list[FloorIncident]:
        return [
            FloorIncident(
                id=incident.incident_id,
                status=_STATUS_CLAIMS.get(incident.status, "open"),
                rca=self._floor_rca(incident),
            )
            for incident in state.incidents
        ]

    def _floor_rca(self, incident: Incident) -> JsonObject | None:
        """A root-cause claim for the floor, or None when nothing here can name a category."""
        category = RULE_CATEGORY.get(incident.fault_family or "")
        if category is None:
            return None
        return {
            "kind": "rca",
            "incident_id": incident.incident_id,
            "services": [incident.service] if incident.service else [],
            "category": category,
            "artifact": self._incident_artifact(incident),
            "narrative": self._incident_narrative(incident),
            "committed": incident.validation_state == "validated",
        }

    async def _publish_claim(self, payload: JsonObject, tick_id: str) -> None:
        try:
            result = await self.agent.call_tool("incident_report", payload)
            if bool(getattr(result, "is_error", False)):
                raise MCPToolCallError("incident_report returned an error", tool="incident_report")
        except Exception as exc:
            # Publishing is best-effort because a dead transport cannot be repaired from inside the agent.
            self.workspace.append_event(
                {
                    "occurred_at": datetime.now(UTC).isoformat(),
                    "event_type": "publishing_floor_failed",
                    "tick_id": tick_id,
                    "kind": payload.get("kind"),
                    "incident_id": payload.get("incident_id"),
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )

    @staticmethod
    def _scored_mapping(state: OrbitState) -> JsonObject:
        if state.scored_mapping:
            return deepcopy(state.scored_mapping)
        return {
            incident.incident_id: list(incident.attribution_ids)
            for incident in state.incidents
            if incident.discovery_source == "alert" and incident.attribution_ids
        }

    @staticmethod
    def _incident_artifact(incident: Incident) -> str:
        """The artifact reference the last remediation implies, in the form the scorer compares."""
        for action in reversed(incident.remediation_program):
            reference = _artifact_reference(action, incident.service)
            if reference:
                return reference
        return f"deployment/{incident.service}" if incident.service else "unknown"

    @staticmethod
    def _incident_narrative(incident: Incident) -> str:
        for claim in reversed(incident.causal_path):
            narrative = claim.get("claim")
            if isinstance(narrative, str) and narrative:
                return narrative
        return incident.narrative or "unknown, investigating"

    def _reconcile_durable_actions(self, state: OrbitState) -> OrbitState:
        ledger = self.workspace.load_ledger()
        actions = ledger.get("actions", {})
        if not isinstance(actions, dict):
            return state
        incidents = {incident.incident_id: incident for incident in state.incidents}
        pending = set(state.pending_validation_incident_ids)
        changed = False
        for action_id, action in actions.items():
            if not isinstance(action_id, str) or not isinstance(action, dict):
                continue
            status = action.get("status")
            if status not in {"succeeded", "ambiguous"}:
                continue
            incident_id = action.get("incident_id")
            if not isinstance(incident_id, str) or incident_id not in incidents:
                continue
            incident = incidents[incident_id]
            recorded_ids = {item.get("action_id") for item in incident.remediation_program}
            remediation_program = incident.remediation_program
            if action_id not in recorded_ids:
                remediation_program = (
                    *remediation_program,
                    {
                        "action_id": action_id,
                        "tool": action.get("tool"),
                        "arguments": action.get("arguments"),
                        "status": status,
                        "recovered_from_ledger": True,
                    },
                )
            causal_path = _upsert_rca_claim(incident.causal_path, action_id, action, incident)
            if remediation_program == incident.remediation_program and causal_path == incident.causal_path:
                continue
            already_validated = incident.validation_state == "validated"
            incidents[incident_id] = replace(
                incident,
                status=(
                    incident.status
                    if already_validated
                    else IncidentStatus.VALIDATING
                    if status == "succeeded"
                    else IncidentStatus.OPEN
                ),
                remediation_program=remediation_program,
                causal_path=causal_path,
                validation_state=(
                    incident.validation_state
                    if already_validated
                    else "pending"
                    if status == "succeeded"
                    else "ambiguous"
                ),
            )
            if not already_validated:
                pending.add(incident_id)
            changed = True
        if not changed:
            return state
        return replace(
            state,
            incidents=tuple(incidents.values()),
            pending_validation_incident_ids=tuple(sorted(pending)),
        )

    async def _global_health_check(self, budget: BudgetState) -> tuple[JsonObject, tuple[JsonObject, ...]]:
        budget.start_tool_call(mutating=False)
        try:
            result = await self.agent.call_tool("get_alerts", {})
        except MCPToolCallError as exc:
            return (
                {
                    "type": "global_health_check",
                    "tool": "get_alerts",
                    "is_error": True,
                    "observation": str(exc),
                },
                (),
            )
        return (
            {
                "type": "global_health_check",
                "tool": "get_alerts",
                "is_error": bool(getattr(result, "is_error", False)),
                "observation": str(getattr(result, "model_observation", result)),
            },
            self._alerts_from_result(getattr(result, "full_result", {})),
        )

    @staticmethod
    def _alerts_from_result(full_result: Any) -> tuple[JsonObject, ...]:
        if not isinstance(full_result, dict):
            return ()
        structured = full_result.get("structuredContent")
        candidate: Any = structured.get("result") if isinstance(structured, dict) else None
        if candidate is None:
            content = full_result.get("content")
            if isinstance(content, list) and content and isinstance(content[0], dict):
                candidate = content[0].get("text")
        if isinstance(candidate, str):
            for parser in (json.loads, ast.literal_eval):
                try:
                    candidate = parser(candidate)
                    break
                except (ValueError, SyntaxError, json.JSONDecodeError):
                    continue
        if isinstance(candidate, dict):
            candidate = candidate.get("alerts")
        if not isinstance(candidate, list) or not all(isinstance(alert, dict) for alert in candidate):
            return ()
        return tuple(dict(alert) for alert in candidate)

    @staticmethod
    def _merge_mapping(
        first: tuple[JsonObject, ...],
        second: tuple[JsonObject, ...],
    ) -> tuple[JsonObject, ...]:
        merged: list[JsonObject] = []
        seen: set[tuple[Any, Any, Any]] = set()
        for item in (*first, *second):
            key = (item.get("source"), item.get("signal_id"), item.get("incident_id"))
            if key not in seen:
                merged.append(item)
                seen.add(key)
        return tuple(merged)

    def _merge_tick_input(self, state: OrbitState, tick: TickInput) -> tuple[OrbitState, tuple[JsonObject, ...]]:
        incidents = {incident.incident_id: incident for incident in state.incidents}
        agenda = {task.task_id: task for task in state.agenda}
        mapping: list[JsonObject] = []
        mapped_signals: set[tuple[str, str]] = set()
        for source, signals in (("alert", tick.alerts), ("customer_report", tick.customer_reports)):
            for signal in signals:
                signal_id = _signal_id(signal, source)
                suffix = _canonical_digest({"source": source, "signal_id": signal_id})
                incident_id = f"inc-{suffix}"
                task_id = f"task-investigate-{suffix}"
                mapping_key = (source, signal_id)
                if mapping_key not in mapped_signals:
                    mapping.append({"signal_id": signal_id, "incident_id": incident_id, "source": source})
                    mapped_signals.add(mapping_key)
                if incident_id in incidents:
                    incident = incidents[incident_id]
                    attribution_ids = incident.attribution_ids
                    if signal_id not in attribution_ids:
                        attribution_ids = (*attribution_ids, signal_id)
                    incidents[incident_id] = replace(
                        incident,
                        status=IncidentStatus.OPEN if incident.status == IncidentStatus.RESOLVED else incident.status,
                        attribution_ids=attribution_ids,
                        validation_state="not_started"
                        if incident.status == IncidentStatus.RESOLVED
                        else incident.validation_state,
                        closed_at=None if incident.status == IncidentStatus.RESOLVED else incident.closed_at,
                        disposition=None if incident.status == IncidentStatus.RESOLVED else incident.disposition,
                    )
                    if task_id not in agenda:
                        agenda[task_id] = AgendaTask(
                            task_id=task_id,
                            kind="investigate",
                            goal=incident.narrative,
                            priority=incident.priority,
                            incident_id=incident_id,
                            created_tick_id=tick.tick_id,
                        )
                    continue

                labels = _nested_object(signal.get("labels"))
                annotations = _nested_object(signal.get("annotations"))
                service = _first_string(
                    signal.get("service"),
                    signal.get("service_name"),
                    labels.get("service"),
                    labels.get("service_name"),
                    labels.get("app"),
                )
                narrative = (
                    _first_string(
                        signal.get("summary"),
                        signal.get("description"),
                        annotations.get("summary"),
                        annotations.get("description"),
                    )
                    or f"Investigate {source} {signal_id}"
                )
                incident = Incident(
                    incident_id=incident_id,
                    discovery_source=source,
                    priority=_priority(signal),
                    attribution_ids=(signal_id,),
                    zone=_first_string(signal.get("zone"), labels.get("zone"), labels.get("region")),
                    service=service,
                    layer=_first_string(signal.get("layer"), labels.get("layer")),
                    fault_family=_first_string(signal.get("alertname"), labels.get("alertname"), signal.get("kind")),
                    narrative=narrative,
                    opened_at=tick.occurred_at,
                )
                incidents[incident_id] = incident
                agenda[task_id] = AgendaTask(
                    task_id=task_id,
                    kind="investigate",
                    goal=narrative,
                    priority=incident.priority,
                    incident_id=incident_id,
                    created_tick_id=tick.tick_id,
                )
        scored_mapping = deepcopy(state.scored_mapping)
        already_mapped = {
            alert_id
            for alert_ids in scored_mapping.values()
            if isinstance(alert_ids, list)
            for alert_id in alert_ids
            if isinstance(alert_id, str)
        }
        for item in mapping:
            if item["source"] != "alert" or item["signal_id"] in already_mapped:
                continue
            scored_mapping.setdefault(item["incident_id"], []).append(item["signal_id"])
            already_mapped.add(item["signal_id"])
        return (
            replace(
                state,
                agenda=tuple(agenda.values()),
                incidents=tuple(incidents.values()),
                scored_mapping=scored_mapping,
            ),
            tuple(mapping),
        )

    @staticmethod
    def _ensure_validation_tasks(state: OrbitState, tick_id: str) -> OrbitState:
        agenda = list(state.agenda)
        existing = {task.incident_id for task in agenda if task.kind == "validate"}
        incidents = {incident.incident_id: incident for incident in state.incidents}
        for incident_id in state.pending_validation_incident_ids:
            if incident_id not in existing and incident_id in incidents:
                agenda.append(
                    AgendaTask(
                        task_id=f"task-validate-{incident_id}",
                        kind="validate",
                        goal=f"Validate recovery for incident {incident_id} using current SLI evidence",
                        priority=200,
                        incident_id=incident_id,
                        created_tick_id=tick_id,
                    )
                )
        return replace(state, agenda=tuple(agenda))

    @staticmethod
    def _select_task(state: OrbitState) -> AgendaTask | None:
        candidates = [task for task in state.agenda if task.status in {TaskStatus.PENDING, TaskStatus.IN_PROGRESS}]
        if not candidates:
            return None
        return max(
            candidates,
            key=lambda task: (
                task.kind == "validate" or task.incident_id in state.pending_validation_incident_ids,
                task.priority,
                -task.attempts,
            ),
        )

    @staticmethod
    def _mark_task_started(state: OrbitState, task_id: str) -> OrbitState:
        return replace(
            state,
            agenda=tuple(
                replace(task, status=TaskStatus.IN_PROGRESS, attempts=task.attempts + 1)
                if task.task_id == task_id
                else task
                for task in state.agenda
            ),
        )

    def _apply_run_result(
        self,
        state: OrbitState,
        selected_task: AgendaTask,
        tick: TickInput,
        result: AutonomousRunResult,
    ) -> OrbitState:
        state = self._apply_model_mapping(state, result)
        incidents = {incident.incident_id: incident for incident in state.incidents}
        pending = set(state.pending_validation_incident_ids)
        successful_mutations = [
            observation
            for observation in result.observations
            if observation.get("type") == "tool_result"
            and observation.get("action_id")
            and not observation.get("is_error", False)
        ]
        ambiguous_mutations = [
            observation
            for observation in result.observations
            if observation.get("type") == "tool_result"
            and observation.get("action_id")
            and observation.get("ambiguous", False)
        ]

        for observation in (*successful_mutations, *ambiguous_mutations):
            incident_id = observation.get("incident_id")
            if not isinstance(incident_id, str) or incident_id not in incidents:
                continue
            incident = incidents[incident_id]
            action = {
                "action_id": observation.get("action_id"),
                "tool": observation.get("tool"),
                "arguments": observation.get("arguments"),
                "status": "ambiguous" if observation.get("ambiguous") else "succeeded",
                "tick_id": tick.tick_id,
            }
            action_evidence = {
                **action,
                "expected_effect": observation.get("expected_effect"),
                "check_after": observation.get("check_after"),
            }
            incidents[incident_id] = replace(
                incident,
                status=IncidentStatus.VALIDATING if not observation.get("ambiguous") else IncidentStatus.OPEN,
                remediation_program=(*incident.remediation_program, action),
                causal_path=_upsert_rca_claim(
                    incident.causal_path,
                    str(observation.get("action_id")),
                    action_evidence,
                    incident,
                ),
                validation_state="pending" if not observation.get("ambiguous") else "ambiguous",
            )
            pending.add(incident_id)

        validation_succeeded = False
        if selected_task.kind == "validate" and selected_task.incident_id in incidents and result.finish is not None:
            incident_id = selected_task.incident_id
            healthy_claim = next(
                (claim for claim in result.finish.claims if _healthy_claim(claim, incident_id)),
                None,
            )
            if healthy_claim is not None:
                incident = incidents[incident_id]
                causal_path = tuple(
                    {
                        **item,
                        "confidence": (
                            "supported_by_recovery"
                            if item.get("action_status") == "succeeded"
                            else "recovery_observed_action_ambiguous"
                        ),
                        "validation": {
                            "tick_id": tick.tick_id,
                            "claim": deepcopy(healthy_claim),
                            "evidence_ref": {
                                "artifact": "events.jsonl",
                                "event_type": "tick_finished",
                                "tick_id": tick.tick_id,
                            },
                        },
                    }
                    if item.get("kind") == "rca_claim"
                    else item
                    for item in incident.causal_path
                )
                incidents[incident_id] = replace(
                    incident,
                    status=IncidentStatus.RESOLVED,
                    causal_path=causal_path,
                    validation_state="validated",
                    green_observations=incident.green_observations + 1,
                    closed_at=tick.occurred_at,
                    disposition="recovered",
                )
                pending.discard(incident_id)
                validation_succeeded = True

        if result.finish is not None and result.finish.agenda:
            agenda = list(result.finish.agenda)
        else:
            agenda = list(state.agenda)
            for index, task in enumerate(agenda):
                if task.task_id != selected_task.task_id:
                    continue
                if selected_task.kind == "patrol" or validation_succeeded or successful_mutations:
                    agenda.pop(index)
                else:
                    agenda[index] = replace(task, status=TaskStatus.PENDING)
                break

        updated = replace(
            state,
            agenda=tuple(agenda),
            incidents=tuple(incidents.values()),
            pending_validation_incident_ids=tuple(sorted(pending)),
        )
        return self._ensure_validation_tasks(updated, tick.tick_id)

    @staticmethod
    def _apply_model_mapping(state: OrbitState, result: AutonomousRunResult) -> OrbitState:
        known_incidents = {incident.incident_id for incident in state.incidents}
        known_alerts = {
            alert_id
            for incident in state.incidents
            if incident.discovery_source == "alert"
            for alert_id in incident.attribution_ids
        }
        candidates: list[Any] = []
        for observation in result.observations:
            if observation.get("type") != "tool_result" or observation.get("tool") != "incident_report":
                continue
            arguments = observation.get("arguments")
            if isinstance(arguments, dict) and arguments.get("kind") == "mapping":
                candidates.append(arguments.get("mapping"))
        if result.finish is not None and result.finish.mapping:
            converted: JsonObject = {}
            for item in result.finish.mapping:
                incident_id, signal_id = item.get("incident_id"), item.get("signal_id")
                if isinstance(incident_id, str) and isinstance(signal_id, str):
                    converted.setdefault(incident_id, []).append(signal_id)
            candidates.append(converted)
        for candidate in reversed(candidates):
            if not isinstance(candidate, dict) or set(candidate) - known_incidents:
                continue
            if not all(
                isinstance(alerts, list) and all(isinstance(alert, str) for alert in alerts)
                for alerts in candidate.values()
            ):
                continue
            mapped_alerts = {alert for alerts in candidate.values() for alert in alerts}
            if mapped_alerts != known_alerts:
                continue
            incidents = {incident.incident_id: incident for incident in state.incidents}
            for incident_id, alert_ids in candidate.items():
                incidents[incident_id] = replace(incidents[incident_id], attribution_ids=tuple(sorted(set(alert_ids))))
            return replace(state, incidents=tuple(incidents.values()), scored_mapping=deepcopy(candidate))
        return state
