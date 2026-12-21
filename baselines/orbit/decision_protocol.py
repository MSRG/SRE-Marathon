"""Strict model-to-runtime decision protocol for ORBIT."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from baselines.orbit.models import ModelCompletion
from baselines.orbit.policy import REPAIR_TOOLS
from baselines.orbit.prompts import build_decision_prompt, build_repair_prompt
from baselines.orbit.schemas import (
    Decision,
    FinishDecision,
    IncidentStatus,
    OrbitState,
    SchemaError,
    WakeEnding,
    decision_from_dict,
)

JSON_FENCE_PATTERN = re.compile(r"\A```(?:json)?\s*\n?(.*?)\n?```\Z", re.IGNORECASE | re.DOTALL)


class DecisionProtocolError(RuntimeError):
    """Raised when a model cannot produce a valid ORBIT decision."""

    def __init__(
        self,
        message: str,
        *,
        responses: tuple[str, ...] = (),
        validation_errors: tuple[str, ...] = (),
        completions: tuple[ModelCompletion, ...] = (),
    ):
        super().__init__(message)
        self.responses = responses
        self.validation_errors = validation_errors
        self.completions = completions


class StructuredCompletionClient(Protocol):
    def complete_with_metadata(self, prompt: str, max_new_tokens: int) -> ModelCompletion: ...


@dataclass(frozen=True)
class DecisionAttempt:
    decision: Decision
    completions: tuple[ModelCompletion, ...]
    repaired: bool
    validation_errors: tuple[str, ...] = ()

    @property
    def input_tokens(self) -> int:
        return sum(completion.input_tokens for completion in self.completions)

    @property
    def output_tokens(self) -> int:
        return sum(completion.output_tokens for completion in self.completions)

    @property
    def total_tokens(self) -> int:
        return sum(completion.total_tokens for completion in self.completions)


def _strip_complete_json_fence(text: str) -> str:
    stripped = text.strip()
    match = JSON_FENCE_PATTERN.fullmatch(stripped)
    return match.group(1).strip() if match else stripped


def parse_decision_text(text: str) -> Decision:
    """Parse exactly one JSON object into a typed ORBIT decision."""
    candidate = _strip_complete_json_fence(text)
    try:
        data = json.loads(candidate)
    except json.JSONDecodeError as exc:
        raise DecisionProtocolError(f"response is not exactly one valid JSON object: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise DecisionProtocolError("decision JSON must be an object")
    try:
        return decision_from_dict(data)
    except (KeyError, TypeError, ValueError, SchemaError) as exc:
        raise DecisionProtocolError(f"decision schema validation failed: {exc}") from exc


def _tool_name(tool: Mapping[str, Any]) -> str | None:
    direct_name = tool.get("name")
    if isinstance(direct_name, str):
        return direct_name
    function = tool.get("function")
    if isinstance(function, dict) and isinstance(function.get("name"), str):
        return function["name"]
    return None


def _validate_context(decision: Decision, state: OrbitState, tools: Sequence[Mapping[str, Any]]) -> None:
    if isinstance(decision, FinishDecision):
        if decision.ending == WakeEnding.FINISHED and (
            state.quiet_ticks < 3 or any(incident.status != IncidentStatus.RESOLVED for incident in state.incidents)
        ):
            raise DecisionProtocolError("ending=finished requires no open incidents and three quiet ticks")
        incident_ids = {incident.incident_id for incident in state.incidents}
        unknown_incidents = {
            task.incident_id
            for task in decision.agenda
            if task.incident_id is not None and task.incident_id not in incident_ids
        }
        if unknown_incidents:
            raise DecisionProtocolError(f"finish agenda references unknown incidents: {sorted(unknown_incidents)}")
        return
    available_tools = {name for tool in tools if (name := _tool_name(tool)) is not None}
    if decision.tool not in available_tools:
        raise DecisionProtocolError(f"tool {decision.tool!r} is not in the available tool catalog")
    task_ids = {task.task_id for task in state.agenda}
    if decision.task_id not in task_ids:
        raise DecisionProtocolError(f"task {decision.task_id!r} is not present in the current agenda")
    if decision.tool in REPAIR_TOOLS:
        if decision.incident_id is None:
            raise DecisionProtocolError(f"repair tool {decision.tool!r} requires an incident_id")
        if not decision.check_after:
            raise DecisionProtocolError(f"repair tool {decision.tool!r} requires a concrete check_after plan")
    if decision.incident_id is not None:
        incident_ids = {incident.incident_id for incident in state.incidents}
        if decision.incident_id not in incident_ids:
            raise DecisionProtocolError(f"incident {decision.incident_id!r} is not present in the current state")


class DecisionProtocol:
    def __init__(self, model_client: StructuredCompletionClient, max_new_tokens: int = 1024):
        if max_new_tokens <= 0:
            raise ValueError("max_new_tokens must be greater than zero")
        self.model_client = model_client
        self.max_new_tokens = max_new_tokens

    def decide(
        self,
        *,
        state: OrbitState,
        tools: Sequence[Mapping[str, Any]],
        remaining_budget: Mapping[str, Any],
        observations: Sequence[Mapping[str, Any]],
    ) -> DecisionAttempt:
        prompt = build_decision_prompt(
            state=state,
            tools=tools,
            remaining_budget=remaining_budget,
            observations=observations,
        )
        first_completion = self.model_client.complete_with_metadata(prompt, self.max_new_tokens)
        try:
            decision = self._parse_and_validate(first_completion.text, state, tools)
        except DecisionProtocolError as first_error:
            repair_prompt = build_repair_prompt(
                previous_response=first_completion.text,
                validation_error=str(first_error),
                state=state,
                tools=tools,
            )
            second_completion = self.model_client.complete_with_metadata(repair_prompt, self.max_new_tokens)
            try:
                decision = self._parse_and_validate(second_completion.text, state, tools)
            except DecisionProtocolError as second_error:
                raise DecisionProtocolError(
                    f"model failed the ORBIT decision protocol after one repair: {second_error}",
                    responses=(first_completion.text, second_completion.text),
                    validation_errors=(str(first_error), str(second_error)),
                    completions=(first_completion, second_completion),
                ) from second_error
            return DecisionAttempt(
                decision=decision,
                completions=(first_completion, second_completion),
                repaired=True,
                validation_errors=(str(first_error),),
            )
        return DecisionAttempt(
            decision=decision,
            completions=(first_completion,),
            repaired=False,
        )

    @staticmethod
    def _parse_and_validate(
        text: str,
        state: OrbitState,
        tools: Sequence[Mapping[str, Any]],
    ) -> Decision:
        decision = parse_decision_text(text)
        _validate_context(decision, state, tools)
        return decision
