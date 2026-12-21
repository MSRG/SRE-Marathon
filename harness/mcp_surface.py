"""Expose guarded harness tools through Model Context Protocol."""

import inspect
import json
import logging
import threading
from typing import Any

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.tools.base import Tool
from mcp.types import CallToolResult, TextContent

from harness.tools import INCIDENT_ARGUMENT, ToolPlane, published_schema

logger = logging.getLogger("marathon.harness.mcp")

SERVER_NAME = "sre-marathon"

TIER_NOTE = {
    "read": "Reads only.",
    "claim": "Publishes a claim to the scored record; changes nothing in the system.",
    "act": "Changes the system.",
    "guarded": f"Changes the system, and requires {INCIDENT_ARGUMENT}.",
}


class GuardedMCPServer(MCPServer):
    """An MCP server whose own tool catalog decides discovery, and only discovery."""

    def __init__(self, plane: ToolPlane, tools: list[Tool]) -> None:
        super().__init__(SERVER_NAME, tools=tools)
        self._plane = plane
        self._published = frozenset(tool.name for tool in tools)

    async def call_tool(self, name: str, arguments: dict, context: Any = None) -> Any:
        if name not in self._published:
            # A name absent from the roster declares no incident payload of its own; the guard denies it regardless, so strip the citation slot rather than trust an unknown schema.
            answer = json.dumps(_call(self._plane, name, arguments, declares_incident=False), sort_keys=True)
            return CallToolResult(content=[TextContent(type="text", text=answer)])
        return await super().call_tool(name, arguments, context)


def build_server(plane: ToolPlane) -> GuardedMCPServer:
    """An MCP server whose roster is the guard's roster and whose logic is the guard."""
    return GuardedMCPServer(plane, [_tool(plane, published) for published in plane.roster()])


def _tool(plane: ToolPlane, published: dict) -> Tool:
    """One roster entry as an MCP tool, carrying the harness's own schema rather than a derived one."""
    name = published["name"]
    schema = _schema(published)
    declares_incident = INCIDENT_ARGUMENT in (published["input_schema"].get("properties") or {})

    # A required nullable field uses explicit null to request removal.
    nullable = frozenset(
        field
        for field in schema.get("required", [])
        if any(option.get("type") == "null" for option in schema["properties"][field].get("anyOf", []))
    )

    async def handler(**arguments: Any) -> str:
        result = _call(plane, name, arguments, declares_incident=declares_incident, nullable=nullable)
        return json.dumps(result, sort_keys=True)

    handler.__name__ = name
    handler.__signature__ = _signature(schema, nullable)
    tool = Tool.from_function(handler, name=name, description=_described(published))
    tool.parameters = schema
    return tool


def _call(
    plane: ToolPlane,
    name: str,
    arguments: dict,
    *,
    declares_incident: bool,
    nullable: frozenset[str] = frozenset(),
) -> dict:
    """One call, through the guard."""
    given = {key: value for key, value in arguments.items() if value is not None or key in nullable}
    payload = given if declares_incident else {k: v for k, v in given.items() if k != INCIDENT_ARGUMENT}
    body: dict = {"arguments": payload}
    if given.get(INCIDENT_ARGUMENT):
        body[INCIDENT_ARGUMENT] = given[INCIDENT_ARGUMENT]
    outcome = plane.call(name, body)
    logger.info("mcp %s -> %s", name, outcome.payload.get("result"))
    return outcome.payload


def _described(published: dict) -> str:
    """The harness's own description, with the tier said out loud as the HTTP surface says it."""
    return f"{published.get('description', '')} {TIER_NOTE.get(published.get('tier', 'read'), '')}".strip()


def _schema(published: dict) -> dict:
    """A tool's schema as this surface presents it."""
    return published_schema(
        json.loads(json.dumps(published["input_schema"])) or {"type": "object"},
        published.get("tier", "read"),
    )


def _signature(schema: dict, nullable: frozenset[str]) -> inspect.Signature:
    """A handler signature matching one schema, so the SDK's argument binding accepts the call."""
    return inspect.Signature(
        [
            inspect.Parameter(
                name,
                inspect.Parameter.KEYWORD_ONLY,
                default=inspect.Parameter.empty if name in nullable else None,
                annotation=_annotation(spec),
            )
            for name, spec in schema["properties"].items()
        ]
    )


def _annotation(spec: dict) -> Any:
    """The Python type one JSON Schema property binds to."""
    return {"string": str, "integer": int, "number": float, "boolean": bool, "object": dict, "array": list}.get(
        spec.get("type"), Any
    )


def serve(plane: ToolPlane, port: int = 0) -> tuple[uvicorn.Server, str]:
    """Start the MCP server on localhost and return it with the URL an agent connects to."""
    config = uvicorn.Config(
        build_server(plane).sse_app(), host="127.0.0.1", port=port, log_level="warning", lifespan="off"
    )
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, daemon=True).start()
    started = threading.Event()
    while not server.started:
        started.wait(0.02)
    return server, f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}/sse"
