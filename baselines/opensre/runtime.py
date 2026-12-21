"""The one module that imports OpenSRE: the MCP plane as its tools, one headless turn per tick."""

import json
import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from baselines.common import handoff, turn
from baselines.common.gate import MappingGate
from baselines.common.handoff import HandoffError
from baselines.common.tools import Session as HttpSession
from baselines.common.turn import ChatResult
from baselines.common.xtrack import TURN_ITERATION_CAP, TURN_TOKEN_CAP, ContractError, Settings
from baselines.opensre.prompt import ACTION_FRAGMENT
from baselines.opensre.roster import ToolSpec, specs
from baselines.opensre.settings import EXTRACTION_MIN_S, opensre_environment, opensre_home

logger = logging.getLogger("marathon.baselines.opensre.runtime")

MCP_TIMEOUT_S = 120.0
CANCEL_GRACE_S = 30.0
"""How long a cancelled turn is given to notice the flag before its answer is treated as absent."""


def run_turn(settings: Settings, turn_number: int) -> int:
    os.environ.update(opensre_environment(settings))
    opensre_home(settings).mkdir(parents=True, exist_ok=True)
    (settings.workspace / "x3").mkdir(exist_ok=True)
    os.chdir(settings.workspace)

    from bootstrap.process import EMBEDDED_PROFILE, configure_process

    configure_process(EMBEDDED_PROFILE)
    plane = McpPlane(settings.mcp_url)
    gate = MappingGate()
    try:
        roster = specs(HttpSession(tool_url=settings.tool_url).roster(), plane.names())
    except ContractError as exc:
        logger.error("%s", exc)
        return 2
    _install(roster, plane, gate)
    chat = OpensreChat(settings, gate, {spec.name: spec for spec in roster})
    return turn.run(settings, turn_number, plane=plane.call, chat=chat, gate=gate, track="x3")


@dataclass(frozen=True)
class _McpConfig:
    """What OpenSRE's MCP client asks of a configuration: the harness's SSE endpoint, no auth."""

    url: str
    command: str = ""
    args: tuple[str, ...] = ()
    timeout_seconds: float = MCP_TIMEOUT_S

    @property
    def mode(self) -> Any:
        from integrations.mcp_transport import McpTransportMode

        return McpTransportMode.SSE

    @property
    def request_headers(self) -> dict[str, str]:
        return {}


class McpPlane:
    """Every tool call, over the harness's MCP surface, through OpenSRE's own client."""

    def __init__(self, url: str) -> None:
        self._config = _McpConfig(url)
        self._options = {
            "session_url": url,
            "stdio_env": {},
            "integration_name": "marathon",
            "config_env_name": "MARATHON_MCP_URL",
        }

    def names(self) -> list[str]:
        from integrations.mcp_client import list_mcp_tools

        return [tool.name for tool in list_mcp_tools(self._config, timeout_entire_operation=True, **self._options)]

    def call(self, name: str, arguments: dict) -> dict:
        """The guard's answer, a denial included."""
        from integrations.mcp_client import call_mcp_tool

        payload = call_mcp_tool(self._config, name, arguments, timeout_call=True, **self._options)
        structured = payload.get("structured_content")
        if isinstance(structured, dict):
            return structured
        text = str(payload.get("text") or "")
        try:
            answer = json.loads(text) if text else {}
        except json.JSONDecodeError:
            answer = None
        if not isinstance(answer, dict):
            return {"result": "error", "error": text or "the tool plane sent no answer"}
        return answer


def _install(roster: list[ToolSpec], plane: McpPlane, gate: MappingGate) -> None:
    """The roster as OpenSRE's only tools, through the installer it boots its own registry with."""
    from core.domain.types.tools import ToolSurface
    from core.tool.contracts import RegisteredTool, SideEffectLevel
    from infrastructure.harness_providers.prompt_fragments import register_action_prompt_fragment
    from infrastructure.harness_providers.tool_registry import ToolSources

    def runner(spec: ToolSpec) -> Callable[..., dict]:
        def run(**arguments: Any) -> dict:
            answer = plane.call(spec.name, arguments)
            if spec.tier == "claim":
                gate.note(arguments, answer)
            return answer

        return run

    tools = [
        RegisteredTool(
            name=spec.name,
            description=spec.description,
            input_schema=spec.input_schema,
            source="marathon",
            run=runner(spec),
            side_effect_level=SideEffectLevel(spec.side_effect_level),
            surfaces=(ToolSurface.ACTION,),
            parallel_safe=spec.parallel_safe,
        )
        for spec in roster
    ]
    ToolSources(registry=_Registry(tools)).install()
    register_action_prompt_fragment(lambda: ACTION_FRAGMENT)


class _Registry:
    """OpenSRE's two-method registry protocol over a fixed list: the same tools on every surface."""

    def __init__(self, tools: list[Any]) -> None:
        self._tools = tools

    def tools_for_surface(self, _surface: Any) -> list[Any]:
        return list(self._tools)

    def tool_map_for_surface(self, _surface: Any) -> dict[str, Any]:
        return {tool.name: tool for tool in self._tools}


class _Console:
    """The console OpenSRE's loop polls between iterations; the flag is the whole interface."""

    cancel_requested = False

    def print(self, *_args: Any, **_kwargs: Any) -> None:
        return None


class _Meter:
    """Counts what a turn spends and raises the cancel flag at the caps."""

    def __init__(self, console: _Console) -> None:
        self.console = console
        self.tokens_in = 0
        self.tokens_out = 0
        self.calls = 0
        self.cap_hit: str | None = None

    def wrap(self, client: Any) -> Any:
        """The client with its `invoke` counted."""
        invoke = client.invoke

        def counted(messages: list[dict], **kwargs: Any) -> Any:
            response = invoke(messages, **kwargs)
            self.count(response)
            return response

        client.invoke = counted
        return client

    def count(self, response: Any) -> None:
        self.calls += 1
        self.tokens_in += int(getattr(response, "input_tokens", 0) or 0)
        self.tokens_out += int(getattr(response, "output_tokens", 0) or 0)
        if self.cap_hit is None and self.tokens_in + self.tokens_out >= TURN_TOKEN_CAP:
            self.cap_hit = "tokens"
        elif self.cap_hit is None and self.calls >= TURN_ITERATION_CAP:
            self.cap_hit = "iterations"
        if self.cap_hit:
            self.console.cancel_requested = True

    def stop(self, reason: str) -> None:
        self.cap_hit = self.cap_hit or reason
        self.console.cancel_requested = True


class OpensreChat:
    """One OpenSRE session, one turn: the wake message in, the answer and its accounting out."""

    def __init__(self, settings: Settings, gate: MappingGate, roster: dict[str, ToolSpec]) -> None:
        self._settings = settings
        self._gate = gate
        self._roster = roster

    def __call__(self, message: str) -> ChatResult:
        from core.agent_harness import AgentSession, SessionConfig
        from core.agent_harness.llm_resolution import default_llm_factory
        from core.agent_harness.ports import TurnBinding
        from core.agent_harness.session.memory_extraction import schedule_memory_extraction
        from core.agent_harness.turns.headless_adapters import BufferOutputSink
        from core.agent_harness.turns.headless_build import DefaultHeadlessBuild
        from core.tool.execution import BeforeToolCallResult, ToolExecutionHooks

        started = time.time()
        console = _Console()
        meter = _Meter(console)
        events: list[dict] = []

        def observe(kind: str, data: dict) -> None:
            if kind in ("tool_start", "tool_end"):
                events.append(
                    {
                        "kind": kind,
                        "t": round(time.time() - started, 3),
                        "id": data.get("id"),
                        "name": data.get("name"),
                        "input": data.get("input"),
                        "output_excerpt": str(data.get("output", ""))[:2000] if kind == "tool_end" else None,
                        "iteration": data.get("iteration"),
                    }
                )

        held: list[dict] = []

        def before(request: Any) -> Any:
            spec = self._roster.get(request.tool_call.name)
            if spec is None:
                return None
            reason = self._gate.decide(spec.tier, request.arguments or {})
            if reason is None:
                return BeforeToolCallResult(approved=True)
            held.append({"name": spec.name, "incident_id": request.arguments.get("incident_id"), "reason": reason})
            return BeforeToolCallResult(blocked=True, terminate=False, reason=reason)

        hooks = ToolExecutionHooks(before_tool_call=before)
        session = AgentSession.start(
            SessionConfig(load_env=False, persistent_tasks=False, open_store=True),
            console=console,
            tool_hooks=hooks,
            tool_event_observer=observe,
        )
        core = session.bound_session
        build = DefaultHeadlessBuild(
            session=core, output=BufferOutputSink(), console=console, tool_event_observer=observe
        )
        agent = build.agent(llm_factory=lambda: meter.wrap(default_llm_factory()))
        agent.bind_turn(TurnBinding(is_tty=False, tool_hooks=hooks))
        session.attach_agent(agent)

        outcome: dict[str, Any] = {}

        def work() -> None:
            try:
                outcome["result"] = session.chat(message)
            except BaseException as exc:  # noqa: BLE001 — carried to the caller's thread
                outcome["error"] = exc

        worker = threading.Thread(target=work, name="opensre-turn", daemon=True)
        worker.start()
        worker.join(self._settings.soft_s)
        if worker.is_alive():
            meter.stop("deadline")
            worker.join(CANCEL_GRACE_S)
        if "error" in outcome:
            raise outcome["error"]

        result = outcome.get("result")
        text = result.primary_response_text if result is not None else ""
        remaining = self._settings.turn_timeout_s - (time.time() - started)
        if meter.cap_hit:
            extraction = "skipped-cap"
        elif remaining < EXTRACTION_MIN_S:
            extraction = "skipped-deadline"
        elif not _has_handoff(text):
            extraction = "skipped-no-handoff"
        else:
            extraction = "ran"
            schedule_memory_extraction(core.cli_agent_messages, wait_for_completion=True)

        details = {
            "session_id": core.session_id,
            "tool_events": events,
            "gate_blocks": held,
            "counts": _counts(result),
            "cancelled": result.cancelled if result is not None else worker.is_alive(),
            "memory_extraction": extraction,
            "memory_after": _memory_files(self._settings),
        }
        return ChatResult(text, meter.tokens_in, meter.tokens_out, meter.calls, meter.cap_hit, details)


def _has_handoff(text: str) -> bool:
    try:
        handoff.parse(text)
    except HandoffError:
        return False
    return True


def _counts(result: Any) -> dict:
    if result is None:
        return {}
    action = result.action_result
    return {
        "planned": action.planned_count,
        "executed": action.executed_count,
        "succeeded": action.executed_success_count,
        "hit_iteration_cap": action.hit_iteration_cap,
    }


def _memory_files(settings: Settings) -> dict[str, str]:
    directory = opensre_home(settings) / "memory"
    if not directory.is_dir():
        return {}
    return {path.name: path.read_text(encoding="utf-8", errors="replace") for path in sorted(directory.glob("*.md"))}
