from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from baselines.orbit.actions import DuplicateActionError, MutationActionLedger
from baselines.orbit.budget import BudgetExceeded, BudgetLimits, BudgetState
from baselines.orbit.decision_protocol import DecisionProtocol, DecisionProtocolError
from baselines.orbit.learning import LearningStore, Lesson
from baselines.orbit.policy import REPAIR_TOOLS, PolicyGuard, PolicyViolation
from baselines.orbit.schemas import AgendaTask, FinishDecision, JsonObject, OrbitState, ToolDecision
from baselines.orbit.tools import SOURCE_FIX_TOOLS, MCPToolCallError


class ToolRegistry(Protocol):
    """Runtime-facing portion of the persistent MCP tool registry."""

    async def connect(self) -> None: ...

    async def close(self) -> None: ...

    def catalog(self) -> list[dict[str, Any]]: ...

    async def call(self, name: str, arguments: Mapping[str, Any]) -> Any: ...


@dataclass(frozen=True)
class AutonomousRunResult:
    """Outcome of one bounded model-driven MCP tool loop."""

    status: str
    observations: tuple[JsonObject, ...]
    model_calls: int
    tool_calls: int
    finish: FinishDecision | None = None
    budget: JsonObject | None = None

    def to_dict(self) -> JsonObject:
        return {
            "status": self.status,
            "model_calls": self.model_calls,
            "tool_calls": self.tool_calls,
            "observations": list(self.observations),
            "finish": self.finish.to_dict() if self.finish is not None else None,
            "budget": self.budget,
        }


class Agent:
    def __init__(
        self,
        model_client,
        tool_registry: ToolRegistry | None = None,
        max_steps=6,
        max_new_tokens=512,
        policy_guard: PolicyGuard | None = None,
        budget_limits: BudgetLimits | None = None,
        action_ledger: MutationActionLedger | None = None,
        learning_store: LearningStore | None = None,
        delegation_enabled: bool = True,
        reset_learning_wake: bool = True,
        delegated_worker: bool = False,
    ):
        if max_steps <= 0:
            raise ValueError("max_steps must be greater than zero")
        if max_new_tokens <= 0:
            raise ValueError("max_new_tokens must be greater than zero")
        self.model_client = model_client
        self.tool_registry = tool_registry
        self.max_steps = max_steps
        self.max_new_tokens = max_new_tokens
        self.policy_guard = policy_guard or PolicyGuard()
        self.budget_limits = budget_limits or BudgetLimits(
            max_model_decisions=max_steps,
            max_tool_calls=max_steps,
        )
        self.action_ledger = action_ledger
        self.learning_store = learning_store
        self.delegation_enabled = delegation_enabled
        self.reset_learning_wake = reset_learning_wake
        self.delegated_worker = delegated_worker
        self._subagent_active = False

    async def __aenter__(self):
        await self.connect_tools()
        return self

    async def __aexit__(self, _exc_type, _exc, _traceback):
        await self.close_tools()

    async def connect_tools(self) -> None:
        """Connect to the harness MCP surface and discover the guard's roster."""
        if self.tool_registry is None:
            raise RuntimeError("the agent has no MCP tool registry configured")
        await self.tool_registry.connect()

    async def close_tools(self) -> None:
        """Close all persistent MCP connections owned by the agent."""
        if self.tool_registry is not None:
            await self.tool_registry.close()

    def available_tools(self) -> Sequence[Mapping[str, Any]]:
        """Return the model-facing tools discovered from the harness MCP surface."""
        if self.tool_registry is None:
            raise RuntimeError("the agent has no MCP tool registry configured")
        catalog = list(self.tool_registry.catalog())
        if not self.delegated_worker:
            catalog = [tool for tool in catalog if _tool_name(tool) not in SOURCE_FIX_TOOLS]
        if self.learning_store is not None:
            catalog.append(APPEND_LESSON_TOOL)
            catalog.append(WRITE_MEMORY_TOOL)
        if self.delegation_enabled:
            catalog.append(SPAWN_SUBAGENT_TOOL)
        return catalog

    async def call_tool(self, name: str, arguments: Mapping[str, Any]):
        """Invoke a discovered MCP tool through the persistent registry."""
        if self.tool_registry is None:
            raise RuntimeError("the agent has no MCP tool registry configured")
        if name in SOURCE_FIX_TOOLS and not self.delegated_worker:
            raise MCPToolCallError(
                f"source-fix tool {name!r} must be called by an incident-scoped subagent",
                tool=name,
            )
        return await self.tool_registry.call(name, arguments)

    def _record_event(self, event: Mapping[str, Any]) -> None:
        if self.tool_registry is None:
            return
        recorder = getattr(self.tool_registry, "record_event", None)
        if callable(recorder):
            recorder(event)

    async def solve(
        self,
        goal: str,
        *,
        state: OrbitState | None = None,
        budget: BudgetState | None = None,
        initial_observations: Sequence[Mapping[str, Any]] = (),
    ) -> AutonomousRunResult:
        """Let the model choose and call discovered MCP tools until it finishes."""
        if not goal.strip():
            raise ValueError("goal must not be empty")
        if state is None:
            state = OrbitState(
                agenda=(
                    AgendaTask(
                        task_id="goal-001",
                        kind="operator_goal",
                        goal=goal.strip(),
                        priority=100,
                    ),
                )
            )

        tools = self.available_tools()
        protocol = DecisionProtocol(self.model_client, max_new_tokens=self.max_new_tokens)
        observations: list[JsonObject] = [
            {"type": "operator_goal", "goal": goal.strip()},
            *(dict(observation) for observation in initial_observations),
        ]
        if self.learning_store is not None:
            if self.reset_learning_wake:
                self.learning_store.reset_wake()
            observations.append({"type": "learning_context", **self.learning_store.context()})
        model_calls = 0
        tool_calls = 0
        run_budget = budget or BudgetState(self.budget_limits)

        if self.action_ledger is not None:
            recovered = self.action_ledger.recover_incomplete()
            if recovered:
                observations.append(
                    {
                        "type": "mutation_recovery",
                        "ambiguous_action_ids": list(recovered),
                    }
                )

        def outcome(status: str, finish: FinishDecision | None = None) -> AutonomousRunResult:
            return AutonomousRunResult(
                status=status,
                observations=tuple(observations),
                model_calls=model_calls,
                tool_calls=tool_calls,
                finish=finish,
                budget=run_budget.to_dict(),
            )

        for step in range(1, self.max_steps + 1):
            try:
                run_budget.start_model_decision()
            except BudgetExceeded as exc:
                observations.append({"type": "budget_exhausted", "step": step, "reason": exc.reason})
                self._record_event(
                    {
                        "event_type": "budget_exhausted",
                        "step": step,
                        "reason": exc.reason,
                        "budget": run_budget.to_dict(),
                    }
                )
                return outcome("budget_exhausted")
            try:
                set_phase = getattr(self.model_client, "set_phase", None)
                if callable(set_phase):
                    set_phase(_model_phase(state))
                attempt = protocol.decide(
                    state=state,
                    tools=tools,
                    remaining_budget=run_budget.remaining(),
                    observations=observations,
                )
            except DecisionProtocolError as exc:
                model_calls += len(exc.completions)
                run_budget.record_tokens(
                    sum(completion.input_tokens for completion in exc.completions),
                    sum(completion.output_tokens for completion in exc.completions),
                )
                for completion in exc.completions:
                    run_budget.record_cost(completion.dollars, completion.remaining_dollars)
                no_op = {
                    "type": "decision_no_op",
                    "step": step,
                    "reason": "model_failed_decision_protocol",
                    "validation_errors": list(exc.validation_errors),
                }
                observations.append(no_op)
                self._record_event(
                    {
                        "event_type": "model_decision_no_op",
                        "step": step,
                        "model_calls": len(exc.completions),
                        "validation_errors": list(exc.validation_errors),
                    }
                )
                return outcome("no_op")
            model_calls += len(attempt.completions)
            run_budget.record_tokens(attempt.input_tokens, attempt.output_tokens)
            for completion in attempt.completions:
                run_budget.record_cost(completion.dollars, completion.remaining_dollars)
            decision = attempt.decision
            decision_event: JsonObject = {
                "event_type": "model_decision",
                "step": step,
                "decision_type": decision.decision_type,
                "repaired": attempt.repaired,
                "validation_errors": list(attempt.validation_errors),
                "input_tokens": attempt.input_tokens,
                "output_tokens": attempt.output_tokens,
                "total_tokens": attempt.total_tokens,
            }
            if isinstance(decision, FinishDecision):
                decision_event["reason"] = decision.reason
                self._record_event(decision_event)
                return outcome("finished", decision)

            if not isinstance(decision, ToolDecision):  # pragma: no cover - closed schema union
                raise TypeError(f"unsupported decision type: {type(decision).__name__}")
            decision_event.update(
                {
                    "task_id": decision.task_id,
                    "incident_id": decision.incident_id,
                    "tool": decision.tool,
                    "expected_effect": decision.expected_effect,
                    "check_after": decision.check_after,
                }
            )
            self._record_event(decision_event)
            try:
                policy = self.policy_guard.check(decision)
                if policy.mutating and self.action_ledger is None:
                    raise PolicyViolation("mutation requires a durable action ledger")
            except PolicyViolation as exc:
                observations.append(
                    {
                        "type": "policy_rejected",
                        "step": step,
                        "task_id": decision.task_id,
                        "tool": decision.tool,
                        "reason": exc.reason,
                    }
                )
                self._record_event(
                    {
                        "event_type": "policy_rejected",
                        "step": step,
                        "task_id": decision.task_id,
                        "incident_id": decision.incident_id,
                        "tool": decision.tool,
                        "reason": exc.reason,
                    }
                )
                continue

            if decision.tool in LOOP_TOOLS:
                try:
                    run_budget.start_tool_call(mutating=False)
                    observation = await self._call_loop_tool(decision, state, run_budget, step)
                except (BudgetExceeded, RuntimeError, ValueError) as exc:
                    observations.append(
                        {"type": "loop_tool_result", "tool": decision.tool, "is_error": True, "observation": str(exc)}
                    )
                    continue
                tool_calls += 1
                observations.append(observation)
                continue

            try:
                run_budget.check_tool_call(mutating=policy.mutating)
            except BudgetExceeded as exc:
                observations.append({"type": "budget_exhausted", "step": step, "reason": exc.reason})
                self._record_event(
                    {
                        "event_type": "budget_exhausted",
                        "step": step,
                        "reason": exc.reason,
                        "budget": run_budget.to_dict(),
                    }
                )
                return outcome("budget_exhausted")

            action_id: str | None = None
            if policy.mutating:
                assert self.action_ledger is not None
                try:
                    action_id = self.action_ledger.reserve(decision)
                except DuplicateActionError as exc:
                    observations.append(
                        {
                            "type": "duplicate_mutation",
                            "step": step,
                            "tool": decision.tool,
                            "action_id": exc.action_id,
                            "action_status": exc.status,
                        }
                    )
                    self._record_event(
                        {
                            "event_type": "mutation_deduplicated",
                            "step": step,
                            "tool": decision.tool,
                            "action_id": exc.action_id,
                            "action_status": exc.status,
                        }
                    )
                    continue

            run_budget.start_tool_call(mutating=policy.mutating)
            try:
                call_arguments = dict(decision.arguments)
                if decision.tool in MCP_GUARDED_REPAIRS and decision.incident_id is not None:
                    call_arguments.setdefault("incident_id", decision.incident_id)
                result = await self.call_tool(decision.tool, call_arguments)
            except MCPToolCallError as exc:
                tool_calls += 1
                if exc.ambiguous:
                    if action_id is not None:
                        assert self.action_ledger is not None
                        self.action_ledger.complete(action_id, "ambiguous", error=str(exc))
                    observations.append(
                        {
                            "type": "tool_result",
                            "step": step,
                            "task_id": decision.task_id,
                            "incident_id": decision.incident_id,
                            "tool": decision.tool,
                            "action_id": action_id,
                            "is_error": True,
                            "ambiguous": True,
                            "observation": str(exc),
                        }
                    )
                    return outcome("ambiguous")
                if action_id is not None:
                    assert self.action_ledger is not None
                    self.action_ledger.complete(action_id, "failed", error=str(exc))
                observations.append(
                    {
                        "type": "tool_result",
                        "step": step,
                        "task_id": decision.task_id,
                        "incident_id": decision.incident_id,
                        "tool": decision.tool,
                        "action_id": action_id,
                        "arguments": decision.arguments,
                        "expected_effect": decision.expected_effect,
                        "check_after": decision.check_after,
                        "is_error": True,
                        "duration_ms": 0,
                        "observation": str(exc),
                    }
                )
                continue
            tool_calls += 1
            is_error = bool(getattr(result, "is_error", False))
            if action_id is not None:
                assert self.action_ledger is not None
                self.action_ledger.complete(action_id, "failed" if is_error else "succeeded")
            observations.append(
                {
                    "type": "tool_result",
                    "step": step,
                    "task_id": decision.task_id,
                    "incident_id": decision.incident_id,
                    "tool": decision.tool,
                    "action_id": action_id,
                    "arguments": decision.arguments,
                    "expected_effect": decision.expected_effect,
                    "check_after": decision.check_after,
                    "is_error": is_error,
                    "duration_ms": int(getattr(result, "duration_ms", 0)),
                    "observation": str(getattr(result, "model_observation", result)),
                }
            )

        return outcome("step_limit")

    async def _call_loop_tool(
        self,
        decision: ToolDecision,
        state: OrbitState,
        budget: BudgetState,
        step: int,
    ) -> JsonObject:
        if decision.tool == "append_lesson":
            if self.learning_store is None:
                raise RuntimeError("charter learning is disabled")
            arguments = decision.arguments
            evidence = str(arguments.get("evidence", ""))
            evidence_validated = any(
                incident.incident_id == evidence and incident.validation_state == "validated"
                for incident in state.incidents
            )
            accepted = self.learning_store.append_lesson(
                Lesson(
                    text=str(arguments.get("text", "")),
                    utility=float(arguments.get("utility", 0.0)),
                    validated=bool(arguments.get("validated", False)) and evidence_validated,
                    evidence=evidence,
                )
            )
            return {
                "type": "loop_tool_result",
                "step": step,
                "tool": decision.tool,
                "is_error": not accepted,
                "observation": "lesson appended" if accepted else "lesson rejected by charter admission policy",
            }
        if decision.tool == "write_memory":
            if self.learning_store is None:
                raise RuntimeError("memory is disabled")
            arguments = decision.arguments
            store = str(arguments.get("store", ""))
            record = arguments.get("record")
            incident_id = str(arguments.get("incident_id", ""))
            incident = next((item for item in state.incidents if item.incident_id == incident_id), None)
            if not isinstance(record, dict) or incident is None:
                raise ValueError("memory write requires an object record and a known incident_id")
            enriched = {
                **record,
                "incident_id": incident_id,
                "service": incident.service,
                "fault_family": incident.fault_family,
                "validated": incident.validation_state == "validated",
            }
            if store == "episodic":
                accepted = self.learning_store.record_episode(enriched)
            elif store == "procedural":
                accepted = self.learning_store.promote_recipe(enriched)
            elif store == "detection":
                accepted = self.learning_store.record_detection(enriched)
            else:
                raise ValueError("memory store must be episodic, procedural, or detection")
            return {
                "type": "loop_tool_result",
                "step": step,
                "tool": decision.tool,
                "is_error": not accepted,
                "observation": f"{store} memory written"
                if accepted
                else "memory write rejected by mode or validation gate",
            }
        if decision.tool != "spawn_subagent":  # pragma: no cover - closed LOOP_TOOLS set
            raise RuntimeError(f"unknown loop tool {decision.tool!r}")
        if not self.delegation_enabled:
            raise RuntimeError("delegation is disabled")
        if self._subagent_active:
            raise RuntimeError("one subagent is already active")

        arguments = decision.arguments
        instruction = str(arguments.get("instruction", "")).strip()
        role = str(arguments.get("role", "specialist")).strip()
        if not instruction:
            raise ValueError("subagent instruction must not be empty")
        requested = int(arguments.get("step_budget", 40))
        if not 1 <= requested <= 40:
            raise ValueError("subagent step_budget must be between 1 and 40")
        granted = budget.grant_subagent_steps(requested)
        requested_tools = arguments.get("tool_subset", [])
        if not isinstance(requested_tools, list) or not all(isinstance(name, str) for name in requested_tools):
            raise ValueError("subagent tool_subset must be a list of tool names")
        if not requested_tools:
            raise ValueError("subagent tool_subset must explicitly grant at least one tool")
        remote_catalog = list(self.tool_registry.catalog()) if self.tool_registry is not None else []
        known = {_tool_name(tool) for tool in remote_catalog}
        subset = set(requested_tools)
        unknown = subset - known
        if unknown:
            raise ValueError(f"subagent requested unknown tools: {sorted(unknown)}")
        incident_id = decision.incident_id or arguments.get("incident_id")
        incident = next(
            (item for item in state.incidents if item.incident_id == incident_id),
            None,
        )
        if incident_id and incident is None:
            raise ValueError(f"subagent references unknown incident: {incident_id}")
        source_fix = bool(subset & SOURCE_FIX_TOOLS)
        if source_fix:
            if incident is None:
                raise ValueError("a source-fix subagent requires a known incident_id")
            if not incident.service:
                raise ValueError("a source-fix subagent requires a diagnosed incident service")
            instruction = "\n\n".join(
                (
                    instruction,
                    _source_fix_contract(incident.incident_id, incident.service),
                )
            )
        incidents = (
            tuple(item for item in state.incidents if item.incident_id == incident_id)
            if incident_id
            else state.incidents
        )
        task = AgendaTask(
            task_id=f"subagent-{step}",
            kind=f"subagent:{role}",
            goal=instruction,
            priority=100,
            incident_id=str(incident_id) if incident_id else None,
        )
        child_state = OrbitState(agenda=(task,), incidents=incidents)
        child = Agent(
            model_client=self.model_client,
            tool_registry=_SubsetToolRegistry(
                self.tool_registry,
                subset,
                bound_incident_id=str(incident_id) if incident_id else None,
                bound_service=incident.service if source_fix and incident is not None else None,
            ),
            max_steps=granted,
            max_new_tokens=self.max_new_tokens,
            policy_guard=self.policy_guard,
            budget_limits=self.budget_limits,
            action_ledger=self.action_ledger,
            learning_store=self.learning_store,
            delegation_enabled=False,
            reset_learning_wake=False,
            delegated_worker=True,
        )
        self._subagent_active = True
        try:
            result = await child.solve(f"Act as {role}. {instruction}", state=child_state, budget=budget)
        finally:
            self._subagent_active = False
        budget.record_subagent_steps(result.model_calls)
        return {
            "type": "loop_tool_result",
            "step": step,
            "tool": decision.tool,
            "is_error": result.status in {"error", "ambiguous"},
            "observation": result.to_dict(),
        }

    def ask(self, user_message):
        return self.model_client.complete(
            prompt=user_message,
            max_new_tokens=self.max_new_tokens,
        )


def _model_phase(state: OrbitState) -> str:
    """Classify the work for proxy metering without exposing model selection to ORBIT."""
    if state.pending_validation_incident_ids:
        return "validate"
    if any(incident.remediation_program for incident in state.incidents):
        return "repair"
    return "diagnose"


def _tool_name(tool: Mapping[str, Any]) -> str | None:
    function = tool.get("function")
    if isinstance(function, dict) and isinstance(function.get("name"), str):
        return function["name"]
    name = tool.get("name")
    return name if isinstance(name, str) else None


class _SubsetToolRegistry:
    """A subagent view over the parent's live MCP session."""

    def __init__(
        self,
        parent: ToolRegistry | None,
        names: set[str],
        *,
        bound_incident_id: str | None = None,
        bound_service: str | None = None,
    ):
        if parent is None:
            raise RuntimeError("the agent has no MCP registry to delegate")
        self.parent = parent
        self.names = names
        self.bound_incident_id = bound_incident_id
        self.bound_service = bound_service

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        return None

    def catalog(self) -> list[dict[str, Any]]:
        return [tool for tool in self.parent.catalog() if _tool_name(tool) in self.names]

    async def call(self, name: str, arguments: Mapping[str, Any]) -> Any:
        if name not in self.names:
            raise MCPToolCallError(f"subagent tool {name!r} is outside its grant", tool=name)
        call_arguments = dict(arguments)
        if name in SOURCE_FIX_TOOLS:
            if self.bound_service is None:
                raise MCPToolCallError(
                    f"source-fix tool {name!r} has no diagnosed service scope",
                    tool=name,
                )
            if str(call_arguments.get("service", "")) != self.bound_service:
                raise MCPToolCallError(
                    f"source-fix tool {name!r} is bound to service {self.bound_service!r}",
                    tool=name,
                )
        if name in MCP_GUARDED_REPAIRS and self.bound_incident_id is not None:
            supplied = call_arguments.get("incident_id")
            if supplied is not None and str(supplied) != self.bound_incident_id:
                raise MCPToolCallError(
                    f"subagent tool {name!r} is bound to incident {self.bound_incident_id!r}",
                    tool=name,
                )
            call_arguments["incident_id"] = self.bound_incident_id
        return await self.parent.call(name, call_arguments)

    def record_event(self, event: Mapping[str, Any]) -> None:
        recorder = getattr(self.parent, "record_event", None)
        if callable(recorder):
            recorder({"delegated": True, **dict(event)})


def _source_fix_contract(incident_id: str, service: str) -> str:
    return f"""Source-fix delegation contract:
- Work only on incident {incident_id!r} and service {service!r}; do not investigate or modify another service.
- Search and read the relevant source before proposing a patch.
- Submit only a minimal unified diff through propose_patch, then build it through build_service_image.
- Do not claim deployment or recovery: the image builder does not deploy, and the parent owns SLI validation.
- If the step or shared budget binds, return the strongest partial result rather than bypassing the tool grant."""


APPEND_LESSON_TOOL: JsonObject = {
    "type": "function",
    "function": {
        "name": "append_lesson",
        "description": "Append one validated, evidence-backed lesson to ORBIT's operating charter.",
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "utility": {"type": "number", "minimum": 0},
                "validated": {"type": "boolean"},
                "evidence": {"type": "string"},
            },
            "required": ["text", "utility", "validated", "evidence"],
        },
    },
}

WRITE_MEMORY_TOOL: JsonObject = {
    "type": "function",
    "function": {
        "name": "write_memory",
        "description": "Write structured episodic memory, or a validation-gated procedural/detection record.",
        "parameters": {
            "type": "object",
            "properties": {
                "store": {"type": "string", "enum": ["episodic", "procedural", "detection"]},
                "incident_id": {"type": "string"},
                "record": {"type": "object"},
            },
            "required": ["store", "incident_id", "record"],
        },
    },
}

SPAWN_SUBAGENT_TOOL: JsonObject = {
    "type": "function",
    "function": {
        "name": "spawn_subagent",
        "description": (
            "Run one bounded specialist sharing this wake's model, MCP guard, incident scope, budget, and audit stream. "
            "Source-fix tools are available only through an incident-scoped subagent."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "role": {"type": "string"},
                "instruction": {"type": "string"},
                "tool_subset": {"type": "array", "items": {"type": "string"}},
                "step_budget": {"type": "integer", "minimum": 1, "maximum": 40},
                "incident_id": {"type": "string"},
            },
            "required": ["role", "instruction", "tool_subset", "step_budget"],
        },
    },
}

LOOP_TOOLS = frozenset({"append_lesson", "write_memory", "spawn_subagent"})
MCP_GUARDED_REPAIRS = REPAIR_TOOLS - {"restart_pod"}
