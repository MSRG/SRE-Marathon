"""Command-line entry point for the ORBIT agent."""

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from baselines.orbit.actions import MutationActionLedger
from baselines.orbit.budget import BudgetLimits
from baselines.orbit.config import OrbitSettings, load_settings
from baselines.orbit.learning import LearningStore, MemoryMode
from baselines.orbit.models import ProxyModelClient
from baselines.orbit.policy import PolicyGuard
from baselines.orbit.runner import OrbitRunner
from baselines.orbit.runtime import Agent
from baselines.orbit.schemas import TickInput
from baselines.orbit.tools import MCPToolRegistry, MCPToolRegistryError
from baselines.orbit.workspace import Workspace


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        description="Minimal ORBIT SRE agent bootstrap.",
    )
    parser.add_argument("--turn", type=int, help="Run one harness invocation for this benchmark tick.")
    commands = parser.add_subparsers(dest="command")
    mcp_parser = commands.add_parser("mcp", help="Inspect or call the harness MCP surface.")
    mcp_commands = mcp_parser.add_subparsers(dest="mcp_command", required=True)
    mcp_commands.add_parser("list", help="Connect to the MCP surface and list ORBIT's tool catalog.")
    call_parser = mcp_commands.add_parser("call", help="Call one tool by its roster name.")
    call_parser.add_argument("tool", help="For example, get_alerts or query_metrics.")
    call_parser.add_argument(
        "--arguments",
        default="{}",
        metavar="JSON",
        help="Tool arguments as one JSON object.",
    )
    solve_parser = commands.add_parser("solve", help="Let the model choose and call tools for one goal.")
    solve_parser.add_argument("goal", help="Operator goal for the bounded autonomous tool loop.")
    once_parser = commands.add_parser("once", help="Execute one complete ORBIT tick.")
    once_parser.add_argument("--batch-file", type=Path, help="Read TickInput JSON from this file.")
    run_parser = commands.add_parser("run", help="Execute ORBIT ticks until interrupted.")
    run_parser.add_argument("--interval", type=int, help="Seconds between ticks; defaults to ORBIT configuration.")
    return parser


def resolve_settings(args: argparse.Namespace) -> OrbitSettings:
    return load_settings()


def build_model_client(settings: OrbitSettings) -> ProxyModelClient:
    return ProxyModelClient(base_url=settings.proxy_url, timeout=settings.model_timeout_seconds)


def build_workspace(settings: OrbitSettings) -> Workspace:
    workspace = Workspace(settings.workspace)
    workspace.initialize()
    return workspace


def build_budget_limits(settings: OrbitSettings) -> BudgetLimits:
    return BudgetLimits(
        soft_deadline_seconds=settings.soft_deadline_seconds,
        hard_deadline_seconds=settings.hard_deadline_seconds,
        # The parent and its one synchronous subagent share this counter.
        max_model_decisions=settings.max_model_steps + settings.max_subagent_steps,
        max_tool_calls=settings.max_tool_calls,
        max_mutations=settings.max_mutations,
        max_tokens=settings.max_tokens,
        max_dollars=settings.max_dollars,
        max_subagent_steps=settings.max_subagent_steps,
    )


def build_tool_registry(settings: OrbitSettings, workspace: Workspace | None = None) -> MCPToolRegistry:
    workspace = workspace or build_workspace(settings)
    return MCPToolRegistry(
        url=settings.mcp_url,
        run_id=settings.run_id,
        event_sink=workspace.append_event,
        sse_read_timeout_seconds=settings.hard_deadline_seconds,
    )


def build_agent(settings: OrbitSettings, workspace: Workspace | None = None) -> Agent:
    workspace = workspace or build_workspace(settings)
    learning = LearningStore(
        workspace.storage,
        mode=MemoryMode(settings.memory_mode),
        frozen_charter=settings.frozen_charter,
    )
    if settings.wipe_memory:
        learning.wipe()
    return Agent(
        model_client=build_model_client(settings),
        tool_registry=build_tool_registry(settings, workspace),
        max_steps=settings.max_model_steps,
        max_new_tokens=1024,
        policy_guard=PolicyGuard(),
        budget_limits=build_budget_limits(settings),
        action_ledger=MutationActionLedger(workspace),
        learning_store=learning,
        delegation_enabled=settings.delegation_enabled,
    )


def build_runner(settings: OrbitSettings, agent: Agent, workspace: Workspace) -> OrbitRunner:
    return OrbitRunner(
        agent=agent,
        workspace=workspace,
        budget_limits=build_budget_limits(settings),
    )


def parse_tool_arguments(value: str) -> dict[str, Any]:
    try:
        arguments = json.loads(value)
    except json.JSONDecodeError as exc:
        raise ValueError(f"--arguments must be valid JSON: {exc.msg}") from exc
    if not isinstance(arguments, dict):
        raise ValueError("--arguments must decode to a JSON object")
    return arguments


async def run_mcp_command(agent: Agent, args: argparse.Namespace) -> int:
    try:
        async with agent:
            if args.mcp_command == "list":
                print(json.dumps(list(agent.available_tools()), ensure_ascii=False, indent=2))
                return 0
            arguments = parse_tool_arguments(args.arguments)
            result = await agent.call_tool(args.tool, arguments)
            print(json.dumps(result.full_result, ensure_ascii=False, indent=2))
            return 1 if result.is_error else 0
    except (MCPToolRegistryError, OSError, ValueError) as exc:
        print(f"MCP error: {exc}", file=sys.stderr)
        return 2


async def run_solve_command(agent: Agent, goal: str) -> int:
    try:
        async with agent:
            result = await agent.solve(goal)
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        return 0 if result.status in {"finished", "no_op"} else 3
    except (MCPToolRegistryError, OSError, RuntimeError, ValueError) as exc:
        print(f"Agent error: {exc}", file=sys.stderr)
        return 2


def load_tick_input(batch_file: Path | None = None) -> TickInput:
    if batch_file is None:
        return TickInput(
            tick_id=f"tick-{uuid4().hex}",
            occurred_at=datetime.now(UTC).isoformat(),
        )
    try:
        data = json.loads(batch_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"could not read valid TickInput JSON from {batch_file}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("TickInput batch file must contain one JSON object")
    return TickInput.from_dict(data)


async def run_once_command(agent: Agent, runner: OrbitRunner, tick: TickInput) -> int:
    try:
        async with agent:
            result = await runner.on_tick(tick)
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        return 0 if result.status not in {"error", "ambiguous"} else 3
    except (MCPToolRegistryError, OSError, RuntimeError, ValueError) as exc:
        print(f"Agent error: {exc}", file=sys.stderr)
        return 2


async def run_forever_command(
    agent: Agent,
    runner: OrbitRunner,
    interval_seconds: int,
    *,
    max_ticks: int | None = None,
) -> int:
    try:
        if interval_seconds <= 0:
            raise ValueError("run interval must be greater than zero")
        completed = 0
        async with agent:
            while max_ticks is None or completed < max_ticks:
                result = await runner.on_tick(load_tick_input())
                print(json.dumps(result.to_dict(), ensure_ascii=False), flush=True)
                completed += 1
                if max_ticks is None or completed < max_ticks:
                    await asyncio.sleep(interval_seconds)
        return 0
    except (MCPToolRegistryError, OSError, RuntimeError, ValueError) as exc:
        print(f"Agent error: {exc}", file=sys.stderr)
        return 2


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    settings = resolve_settings(args)
    workspace = build_workspace(settings)
    agent = build_agent(settings, workspace)
    if args.turn is not None:
        tick = TickInput(
            tick_id=f"tick-{args.turn}",
            occurred_at=datetime.now(UTC).isoformat(),
        )
        return asyncio.run(run_once_command(agent, build_runner(settings, agent, workspace), tick))
    if args.command == "mcp":
        return asyncio.run(run_mcp_command(agent, args))
    if args.command == "solve":
        return asyncio.run(run_solve_command(agent, args.goal))
    if args.command in {"once", "run"}:
        runner = build_runner(settings, agent, workspace)
        if args.command == "once":
            try:
                tick = load_tick_input(args.batch_file)
            except ValueError as exc:
                print(f"Input error: {exc}", file=sys.stderr)
                return 2
            return asyncio.run(run_once_command(agent, runner, tick))
        interval = args.interval if args.interval is not None else settings.tick_interval_seconds
        try:
            return asyncio.run(run_forever_command(agent, runner, interval))
        except KeyboardInterrupt:
            return 130
    prompt = "You are a helpful SRE assistant. Please provide a brief summary of the current system status."
    result = agent.ask(prompt)
    if result is not None:
        print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
