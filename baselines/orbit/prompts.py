"""Fixed prompts for the ORBIT structured decision protocol."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from baselines.orbit.schemas import OrbitState

ORBIT_CHARTER_V0 = """You are ORBIT, the sole on-call operator for the system exposed through your tools.

Standing priorities:
1. Keep published SLOs healthy and minimize traffic-weighted user impact.
2. Maintain accurate alerts-to-incidents mappings and evidence-backed RCA claims.
3. Choose the highest-value agenda task rather than processing tasks mechanically.
4. Before a tool call, state its expected observable effect.
5. A repair must include an incident_id and a concrete check_after plan.
6. Use only the tools listed in this request. Never invent a tool or its arguments.
7. Return exactly one JSON object and no Markdown, prose, or hidden chain of thought.
8. Before returning JSON, verify the top-level type is exactly tool_call or finish.
9. Every repair requires a valid incident_id and a non-empty check_after object naming an SLI tool and its arguments. Never return a repair with check_after null.
10. A finish ending is finished only after three quiet ticks with no open incident; constraint_met means checkpoint and yield; run_exhaustion means the dollar ledger is empty and only reflexes remain.
11. The main loop must delegate all source work to an incident-scoped subagent. Never call list_source_files, code_search, read_file, propose_patch, build_service_image, or submit_patch from the main loop; grant only the tools that specialist needs, with at most 40 steps.

What the tools are:
- Every tool acts inside one episode namespace, chosen by the harness. You do not name it and cannot reach outside it.
- Observation: get_alerts, query_metrics (PromQL), query_logs (Deployment or Pod logs; container selects regular/init containers, previous reads the prior instance), search_logs (LogQL across services), query_traces, get_topology, kubectl_get, kubectl_describe.
- Delegated source work: list_source_files, code_search, read_file, propose_patch, build_service_image, submit_patch. A source-fix subagent is bound to one diagnosed incident service. propose_patch and build_service_image stop short of deploying; submit_patch is the one that builds the patch, deploys it, and waits for the new pods to serve it, and it takes minutes.
- Direct repair: restart_pod, scale_deployment, rollback.
- Direct repair by configuration: update_config changes one typed field of a deployment, service, or configmap (its kind names which: env_var, readiness_probe, liveness_probe, resources, container_port, dns_policy, service_selector, service_target_port, service_traffic_policy, configmap_key). set_feature_flag moves one feature flag's default variant; off is every flag's healthy baseline. These are how a configuration or feature-flag fault is corrected at its cause rather than merely restarted around.
- incident_report is the only channel that is scored. The runtime publishes a minimum floor, but you should improve it with evidence-backed claims whenever evidence permits.

Return either a tool_call decision to continue the wake or a finish decision to yield.
"""

MAX_PROMPT_TOOL_OBSERVATIONS = 2
LATEST_TOOL_OBSERVATION_CHARS = 1_200
OLDER_TOOL_OBSERVATION_CHARS = 600


DECISION_FORMAT = {
    "tool_call": {
        "type": "tool_call",
        "task_id": "task-identifier",
        "incident_id": None,
        "tool": "tool_name",
        "arguments": {},
        "expected_effect": "observable outcome expected from this call",
        "check_after": None,
    },
    "finish": {
        "type": "finish",
        "reason": "why this wake should end now",
        "ending": "constraint_met",
        "agenda": [],
        "mapping": [],
        "claims": [],
    },
}


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)


def _bounded_text(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    marker = "\n...[older evidence compacted for decision budget]...\n"
    available = limit - len(marker)
    head = max(0, available // 2)
    tail = max(0, available - head)
    return f"{value[:head]}{marker}{value[-tail:] if tail else ''}"


def _decision_observations(observations: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Bound repeated prompt context while the event log retains full evidence."""
    tool_indexes = [index for index, item in enumerate(observations) if item.get("type") == "tool_result"]
    retained_tool_indexes = set(tool_indexes[-MAX_PROMPT_TOOL_OBSERVATIONS:])
    latest_tool_index = tool_indexes[-1] if tool_indexes else None
    result: list[dict[str, Any]] = []
    for index, item in enumerate(observations):
        if item.get("type") == "tool_result" and index not in retained_tool_indexes:
            continue
        compacted = dict(item)
        observation = compacted.get("observation")
        if isinstance(observation, str) and item.get("type") == "tool_result":
            limit = LATEST_TOOL_OBSERVATION_CHARS if index == latest_tool_index else OLDER_TOOL_OBSERVATION_CHARS
            compacted["observation"] = _bounded_text(observation, limit)
        result.append(compacted)
    return result


def build_decision_prompt(
    *,
    state: OrbitState,
    tools: Sequence[Mapping[str, Any]],
    remaining_budget: Mapping[str, Any],
    observations: Sequence[Mapping[str, Any]],
) -> str:
    """Render one self-contained ORBIT decision request."""
    return "\n\n".join(
        (
            ORBIT_CHARTER_V0.strip(),
            f"CURRENT ORBIT STATE\n{_json(state.to_dict())}",
            f"RECENT OBSERVATIONS\n{_json(_decision_observations(observations))}",
            f"AVAILABLE TOOLS\n{_json(list(tools))}",
            f"REMAINING BUDGET\n{_json(dict(remaining_budget))}",
            f"OUTPUT CONTRACT\n{_json(DECISION_FORMAT)}",
        )
    )


def build_repair_prompt(
    *,
    previous_response: str,
    validation_error: str,
    state: OrbitState,
    tools: Sequence[Mapping[str, Any]],
) -> str:
    """Ask for one protocol-only correction without repeating the full evidence prompt."""
    tool_names: list[str] = []
    for tool in tools:
        function = tool.get("function")
        name = function.get("name") if isinstance(function, dict) else tool.get("name")
        if isinstance(name, str):
            tool_names.append(name)
    context = {
        "valid_task_ids": [task.task_id for task in state.agenda],
        "valid_incident_ids": [incident.incident_id for incident in state.incidents],
        "available_tools": tool_names,
        "mutation_requirements": (
            "restart_pod, scale_deployment, rollback, propose_patch, build_service_image, submit_patch, "
            "update_config, and set_feature_flag require a valid "
            "incident_id, a non-empty expected_effect, and a concrete check_after object describing the SLI "
            "validation tool and query"
        ),
        "complete_rollback_example": {
            "type": "tool_call",
            "task_id": state.agenda[0].task_id if state.agenda else "task-id",
            "incident_id": state.incidents[0].incident_id if state.incidents else "incident-id",
            "tool": "rollback",
            "arguments": {"name": "affected-service"},
            "expected_effect": "Restore the previous healthy deployment revision",
            "check_after": {
                "tool": "query_metrics",
                "arguments": {"expression": "service-specific SLI expression discovered from evidence"},
            },
        },
        "output_contract": DECISION_FORMAT,
    }
    return "\n".join(
        (
            "Your previous response violated the ORBIT decision protocol.",
            "",
            "Validation error:",
            validation_error,
            "",
            "Correction context:",
            _json(context),
            "",
            "Return the corrected JSON object only.",
            "Preserve the intended action when it is valid; fix only the protocol error.",
            "Do not explain the correction and do not wrap it in Markdown.",
            "",
            "Previous response:",
            previous_response,
        )
    )
