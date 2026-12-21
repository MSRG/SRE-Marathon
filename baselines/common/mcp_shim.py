"""A stdio MCP server that is the harness's MCP surface, reached by an agent that speaks only stdio."""

import asyncio
import inspect
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any

from mcp import ClientSession
from mcp.client.sse import sse_client
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.tools.base import Tool

from baselines.common.gate import GATE_FILE_ENV, LOG_FILE_ENV, MappingGate
from baselines.common.tools import Session

logger = logging.getLogger("marathon.baselines.mcp_shim")

SERVER_NAME = "sre-marathon"
SSE_TIMEOUT_S = 30.0
SSE_READ_TIMEOUT_S = 300.0


class Bridge:
    """The roster as stdio tools, each forwarding to one open session against the harness."""

    def __init__(
        self, upstream: ClientSession, tiers: dict[str, str], gate: MappingGate, gate_file: Path, log: Path | None
    ):
        self._upstream = upstream
        self._tiers = tiers
        self._gate = gate
        self._gate_file = gate_file
        self._log = log
        self._started = time.time()

    def tool(self, listed: Any) -> Tool:
        """One listed tool, with the harness's schema set back verbatim (as the surface itself does)."""
        name = listed.name
        schema = listed.input_schema or {"type": "object", "properties": {}}
        schema.setdefault("properties", {})

        async def handler(**arguments: Any) -> str:
            return json.dumps(await self.call(name, arguments), sort_keys=True)

        handler.__name__ = name
        handler.__signature__ = _signature(schema)
        tool = Tool.from_function(handler, name=name, description=listed.description or "")
        tool.parameters = schema
        return tool

    async def call(self, name: str, arguments: dict) -> dict:
        given = {key: value for key, value in arguments.items() if value is not None}
        tier = self._tiers.get(name, "read")
        reason = self._gate.decide(tier, given)
        if reason is not None:
            answer = {"result": "held", "error": reason}
        else:
            answer = _answer(await self._upstream.call_tool(name, given))
            if tier == "claim":
                self._gate.note(given, answer)
                self._gate.save(self._gate_file)
        self._record(
            {
                "t": round(time.time() - self._started, 3),
                "name": name,
                "tier": tier,
                "arguments": given,
                "answer": answer,
            }
        )
        return answer

    def _record(self, line: dict) -> None:
        if self._log is None:
            return
        with self._log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, sort_keys=True) + "\n")


def _answer(result: Any) -> dict:
    """The guard's answer, which the surface sends as JSON text."""
    text = "".join(getattr(part, "text", "") for part in result.content or [])
    try:
        answer = json.loads(text) if text else {}
    except json.JSONDecodeError:
        answer = None
    if not isinstance(answer, dict):
        return {"result": "error", "error": text or "the tool plane sent no answer"}
    return answer


def _signature(schema: dict) -> inspect.Signature:
    """A handler signature matching the schema, every parameter optional: what a call lacks is the guard's to judge, not this process's (the same rule as `harness/mcp_surface.py`)."""
    kinds = {"string": str, "integer": int, "number": float, "boolean": bool, "object": dict, "array": list}
    return inspect.Signature(
        [
            inspect.Parameter(
                name, inspect.Parameter.KEYWORD_ONLY, default=None, annotation=kinds.get(spec.get("type"), Any)
            )
            for name, spec in schema["properties"].items()
        ]
    )


async def serve(mcp_url: str, tool_url: str, gate_file: Path, log: Path | None) -> None:
    tiers = {str(tool["name"]): str(tool.get("tier", "read")) for tool in Session(tool_url=tool_url).roster()}
    async with (
        sse_client(mcp_url, timeout=SSE_TIMEOUT_S, sse_read_timeout=SSE_READ_TIMEOUT_S) as (read, write),
        ClientSession(read, write) as upstream,
    ):
        await upstream.initialize()
        listed = (await upstream.list_tools()).tools
        bridge = Bridge(upstream, tiers, MappingGate.load(gate_file), gate_file, log)
        server = MCPServer(SERVER_NAME, tools=[bridge.tool(tool) for tool in listed], log_level="WARNING")
        logger.info("bridging %d tools from %s", len(listed), mcp_url)
        await server.run_stdio_async()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s", stream=sys.stderr)
    try:
        mcp_url, tool_url, gate_file = (
            os.environ["MARATHON_MCP_URL"],
            os.environ["MARATHON_TOOL_URL"],
            os.environ[GATE_FILE_ENV],
        )
    except KeyError as exc:
        logger.error("the adapter must set %s", exc)
        return 2
    log = os.environ.get(LOG_FILE_ENV)
    asyncio.run(serve(mcp_url, tool_url, Path(gate_file), Path(log) if log else None))
    return 0


if __name__ == "__main__":
    sys.exit(main())
