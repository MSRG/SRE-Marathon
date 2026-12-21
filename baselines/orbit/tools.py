"""Persistent MCP tool discovery and invocation for ORBIT."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from mcp import ClientSession
from mcp.client.sse import sse_client
from mcp.shared.exceptions import MCPError
from mcp.types import CONNECTION_CLOSED, PaginatedRequestParams

from baselines.orbit.schemas import JsonObject

# Keep enough head/tail evidence for diagnosis while leaving room for several iterative observations inside the 30K per-tick token budget.
MODEL_OBSERVATION_LIMIT = 4_000
REQUEST_TIMEOUT_ERROR_CODE = 408


class MCPToolRegistryError(RuntimeError):
    """Base exception for MCP registry failures."""


class MCPToolDiscoveryError(MCPToolRegistryError):
    """Raised when the fixed ORBIT tool catalog cannot be discovered."""


class MCPToolCallError(MCPToolRegistryError):
    """Raised when a registered MCP tool cannot be called reliably."""

    def __init__(self, message: str, *, tool: str, ambiguous: bool = False):
        super().__init__(message)
        self.tool = tool
        self.ambiguous = ambiguous


class MCPClientSession(Protocol):
    async def initialize(self) -> Any: ...

    async def list_tools(self, *, params: PaginatedRequestParams | None = None) -> Any: ...

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any: ...


SessionFactory = Callable[[str, float, float], AbstractAsyncContextManager[MCPClientSession]]
EventSink = Callable[[Mapping[str, Any]], None]


@dataclass(frozen=True)
class ToolRoute:
    """One tool ORBIT requires from the guard's roster, and how ORBIT treats it."""

    name: str
    repairs: bool
    replay_safe: bool


TOOL_ROUTES = (
    ToolRoute("get_alerts", False, True),
    ToolRoute("query_metrics", False, True),
    ToolRoute("query_logs", False, True),
    ToolRoute("query_traces", False, True),
    ToolRoute("get_topology", False, True),
    ToolRoute("search_logs", False, True),
    ToolRoute("kubectl_list", False, True),
    ToolRoute("kubectl_get", False, True),
    ToolRoute("kubectl_describe", False, True),
    ToolRoute("check_product", False, True),
    ToolRoute("list_source_files", False, True),
    ToolRoute("code_search", False, True),
    ToolRoute("read_file", False, True),
    ToolRoute("incident_report", False, False),
    ToolRoute("restart_pod", True, False),
    ToolRoute("scale_deployment", True, False),
    ToolRoute("rollback", True, False),
    ToolRoute("update_config", True, False),
    ToolRoute("set_feature_flag", True, False),
    ToolRoute("propose_patch", True, False),
    ToolRoute("build_service_image", True, False),
    ToolRoute("submit_patch", True, False),
    ToolRoute("recreate_service", True, False),
    ToolRoute("restore_rollout_strategy", True, False),
    ToolRoute("restore_deployment_field", True, False),
    ToolRoute("get_repair_evidence", False, True),
    ToolRoute("delete_network_policy", True, False),
    ToolRoute("stop_managed_job", True, False),
    ToolRoute("restore_load_generator", True, False),
    ToolRoute("restore_managed_admission", True, False),
    ToolRoute("restore_cluster_dns", True, False),
    ToolRoute("restore_admission_policy", True, False),
    ToolRoute("restore_cleanup_controller_access", True, False),
    ToolRoute("restore_shared_valkey_auth", True, False),
    ToolRoute("clear_managed_valkey_keys", True, False),
    ToolRoute("restore_managed_toleration", True, False),
    ToolRoute("restore_managed_priority", True, False),
    ToolRoute("remove_managed_limit_range", True, False),
    ToolRoute("remove_managed_frontend_claim", True, False),
    ToolRoute("update_dns_rule", True, False),
    ToolRoute("restore_rbac_rule", True, False),
    ToolRoute("create_gateway_configmap", True, False),
    ToolRoute("set_statefulset_zone", True, False),
)

SOURCE_FIX_TOOLS = frozenset(
    {"list_source_files", "code_search", "read_file", "propose_patch", "build_service_image", "submit_patch"}
)
"""MCP tools reserved for a bounded, incident-scoped software-engineering subagent."""


@dataclass(frozen=True)
class RegisteredTool:
    """One discovered tool, described exactly as the harness published it."""

    name: str
    description: str
    input_schema: JsonObject
    repairs: bool
    replay_safe: bool

    def to_model_tool(self) -> JsonObject:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": deepcopy(self.input_schema),
            },
        }


@dataclass(frozen=True)
class ToolCallResult:
    """Full persisted MCP result plus the bounded observation sent to the model."""

    tool: str
    full_result: JsonObject
    model_observation: str
    is_error: bool
    duration_ms: int
    truncated: bool
    reconnected: bool


@dataclass
class _Connection:
    stack: AsyncExitStack
    session: MCPClientSession


@asynccontextmanager
async def _open_sse_session(
    url: str,
    timeout: float,
    sse_read_timeout: float,
) -> AsyncIterator[MCPClientSession]:
    async with (
        sse_client(url, timeout=timeout, sse_read_timeout=sse_read_timeout) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream) as session,
    ):
        yield session


SDK_FIELD_ALIASES = {"inputSchema": "input_schema", "nextCursor": "next_cursor"}
"""The result fields the SDK spells two ways."""


def _tool_value(tool: Any, name: str) -> Any:
    """One field of an MCP result, under whichever of its spellings this object happens to use."""
    spellings = (name, SDK_FIELD_ALIASES.get(name, name))
    if isinstance(tool, Mapping):
        return next((tool[key] for key in spellings if key in tool), None)
    return next((getattr(tool, key) for key in spellings if hasattr(tool, key)), None)


def _result_dict(result: Any) -> JsonObject:
    if isinstance(result, Mapping):
        return dict(result)
    model_dump = getattr(result, "model_dump", None)
    if callable(model_dump):
        data = model_dump(mode="json", by_alias=True, exclude_none=False)
        if isinstance(data, dict):
            return data
    raise TypeError("MCP tool returned a result that could not be serialized")


def _bounded_observation(serialized: str, limit: int) -> tuple[str, bool]:
    if len(serialized) <= limit:
        return serialized, False
    marker = "\n...[tool result truncated]...\n"
    if limit <= len(marker):
        return marker[:limit], True
    available = limit - len(marker)
    head = available // 2
    tail = available - head
    return f"{serialized[:head]}{marker}{serialized[-tail:]}", True


def _tool_payload(full_result: JsonObject) -> JsonObject | None:
    structured = full_result.get("structuredContent")
    if isinstance(structured, dict):
        candidate = structured.get("result", structured)
        if isinstance(candidate, dict):
            return candidate
        if isinstance(candidate, str):
            try:
                parsed = json.loads(candidate)
            except json.JSONDecodeError:
                pass
            else:
                if isinstance(parsed, dict):
                    return parsed
    content = full_result.get("content")
    if isinstance(content, list) and content and isinstance(content[0], dict):
        text = content[0].get("text")
        if isinstance(text, str):
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                return None
            if isinstance(parsed, dict):
                return parsed
    return None


def _retryable_mcp_error(error: MCPError) -> bool:
    return error.code in {CONNECTION_CLOSED, REQUEST_TIMEOUT_ERROR_CODE}


class MCPToolRegistry:
    """Maintain one MCP SSE session to the guard and expose ORBIT's fixed tool catalog."""

    def __init__(
        self,
        *,
        url: str,
        run_id: str,
        event_sink: EventSink,
        session_factory: SessionFactory = _open_sse_session,
        request_timeout_seconds: float = 5,
        sse_read_timeout_seconds: float = 300,
        model_observation_limit: int = MODEL_OBSERVATION_LIMIT,
    ):
        if not url.strip():
            raise ValueError("url must not be empty; the harness injects it as MARATHON_MCP_URL")
        if not run_id.strip():
            raise ValueError("run_id must not be empty")
        if request_timeout_seconds <= 0:
            raise ValueError("request_timeout_seconds must be greater than zero")
        if sse_read_timeout_seconds <= 0:
            raise ValueError("sse_read_timeout_seconds must be greater than zero")
        if model_observation_limit <= 0:
            raise ValueError("model_observation_limit must be greater than zero")

        self.url = url.strip()
        self.run_id = run_id
        self.event_sink = event_sink
        self.session_factory = session_factory
        self.request_timeout_seconds = request_timeout_seconds
        self.sse_read_timeout_seconds = sse_read_timeout_seconds
        self.model_observation_limit = model_observation_limit
        self._connection: _Connection | None = None
        self._registered: dict[str, RegisteredTool] = {}

    async def __aenter__(self) -> MCPToolRegistry:
        await self.connect()
        return self

    async def __aexit__(self, _exc_type: Any, _exc: Any, _traceback: Any) -> None:
        await self.close()

    async def connect(self) -> None:
        """Open the session and validate the fixed public catalog."""
        if self._connection is not None:
            return
        try:
            self._connection, self._registered = await self._connect(attempts=2)
        except Exception as exc:
            await self.close()
            if isinstance(exc, MCPToolRegistryError):
                raise
            raise MCPToolDiscoveryError(f"could not connect to the MCP tool catalog: {exc}") from exc

    async def close(self) -> None:
        """Close the persistent SSE session."""
        connection = self._connection
        self._connection = None
        self._registered.clear()
        if connection is not None:
            await connection.stack.aclose()

    def catalog(self) -> list[JsonObject]:
        """Return the model-facing catalog in stable name order."""
        if not self._registered:
            raise MCPToolDiscoveryError("MCP tool registry is not connected")
        return [tool.to_model_tool() for tool in self._registered.values()]

    def record_event(self, event: Mapping[str, Any]) -> None:
        """Persist a runtime event through the registry's configured sink."""
        self._emit_event(event)

    async def call(self, name: str, arguments: Mapping[str, Any]) -> ToolCallResult:
        """Call one tool, persist the full result, and bound the model observation."""
        registered = self._registered.get(name)
        if registered is None:
            raise MCPToolCallError(f"tool {name!r} is not registered", tool=name)
        call_arguments = dict(arguments)
        try:
            json.dumps(call_arguments)
        except (TypeError, ValueError) as exc:
            raise MCPToolCallError(f"arguments for tool {name!r} are not JSON serializable", tool=name) from exc

        started_at = time.monotonic()
        self._emit_event(
            {
                "event_type": "tool_call_started",
                "run_id": self.run_id,
                "tool": name,
                "endpoint": self.url,
                "arguments": call_arguments,
            }
        )

        reconnected = False
        try:
            result = await self._call_once(registered, call_arguments)
        except MCPError as exc:
            if not _retryable_mcp_error(exc):
                error = MCPToolCallError(f"MCP rejected tool {name!r}: {exc}", tool=name)
                self._emit_failed_event(registered, call_arguments, started_at, error, reconnected=False)
                raise error from exc
            result, reconnected = await self._recover_call(
                registered,
                call_arguments,
                started_at,
                exc,
            )
        except Exception as exc:
            result, reconnected = await self._recover_call(
                registered,
                call_arguments,
                started_at,
                exc,
            )

        duration_ms = max(0, round((time.monotonic() - started_at) * 1000))
        try:
            full_result = _result_dict(result)
            serialized = json.dumps(full_result, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError) as exc:
            error = MCPToolCallError(
                f"result from tool {name!r} could not be serialized: {exc}",
                tool=name,
                ambiguous=not registered.replay_safe,
            )
            self._emit_failed_event(registered, call_arguments, started_at, error, reconnected=reconnected)
            raise error from exc
        model_observation, truncated = _bounded_observation(serialized, self.model_observation_limit)
        payload = _tool_payload(full_result)
        is_error = bool(full_result.get("isError", False)) or (
            payload is not None and payload.get("result") in {"denied", "error"}
        )
        self._emit_event(
            {
                "event_type": "tool_call_finished",
                "run_id": self.run_id,
                "tool": name,
                "endpoint": self.url,
                "arguments": call_arguments,
                "duration_ms": duration_ms,
                "is_error": is_error,
                "reconnected": reconnected,
                "truncated_for_model": truncated,
                "model_observation_chars": len(model_observation),
                "result": full_result,
            }
        )
        return ToolCallResult(
            tool=name,
            full_result=full_result,
            model_observation=model_observation,
            is_error=is_error,
            duration_ms=duration_ms,
            truncated=truncated,
            reconnected=reconnected,
        )

    async def _recover_call(
        self,
        registered: RegisteredTool,
        arguments: JsonObject,
        started_at: float,
        first_error: Exception,
    ) -> tuple[Any, bool]:
        name = registered.name
        try:
            await self._reconnect()
        except Exception as reconnect_error:
            error = MCPToolCallError(
                f"tool {name!r} failed and the MCP endpoint could not reconnect: {reconnect_error}",
                tool=name,
                ambiguous=not registered.replay_safe,
            )
            self._emit_failed_event(registered, arguments, started_at, error, reconnected=False)
            raise error from first_error

        if not registered.replay_safe:
            error = MCPToolCallError(
                f"tool {name!r} failed after dispatch; connection restored but the call was not replayed",
                tool=name,
                ambiguous=True,
            )
            self._emit_failed_event(registered, arguments, started_at, error, reconnected=True)
            raise error from first_error

        try:
            result = await self._call_once(self._registered[name], arguments)
        except Exception as second_error:
            error = MCPToolCallError(
                f"tool {name!r} failed after one reconnect: {second_error}",
                tool=name,
            )
            self._emit_failed_event(registered, arguments, started_at, error, reconnected=True)
            raise error from second_error
        return result, True

    async def _connect(self, *, attempts: int) -> tuple[_Connection, dict[str, RegisteredTool]]:
        last_error: Exception | None = None
        for _attempt in range(attempts):
            try:
                return await self._open_and_discover()
            except MCPToolDiscoveryError:
                raise
            except Exception as exc:
                last_error = exc
        raise MCPToolDiscoveryError(
            f"could not connect to the MCP surface at {self.url!r} after {attempts} attempt(s): {last_error}"
        ) from last_error

    async def _open_and_discover(self) -> tuple[_Connection, dict[str, RegisteredTool]]:
        stack = AsyncExitStack()
        try:
            session = await stack.enter_async_context(
                self.session_factory(self.url, self.request_timeout_seconds, self.sse_read_timeout_seconds)
            )
            await session.initialize()
            remote_tools = await self._list_all_tools(session)
            registered = self._register_tools(remote_tools)
            return _Connection(stack=stack, session=session), registered
        except BaseException:
            await stack.aclose()
            raise

    async def _list_all_tools(self, session: MCPClientSession) -> list[Any]:
        tools: list[Any] = []
        cursor: str | None = None
        seen_cursors: set[str] = set()
        while True:
            response = await session.list_tools(params=PaginatedRequestParams(cursor=cursor))
            page = _tool_value(response, "tools")
            if not isinstance(page, list):
                raise MCPToolDiscoveryError("MCP list_tools response did not contain a tool list")
            tools.extend(page)
            next_cursor = _tool_value(response, "nextCursor")
            if next_cursor is None:
                return tools
            if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
                raise MCPToolDiscoveryError("MCP list_tools returned an invalid pagination cursor")
            seen_cursors.add(next_cursor)
            cursor = next_cursor

    def _register_tools(self, remote_tools: list[Any]) -> dict[str, RegisteredTool]:
        by_name: dict[str, Any] = {}
        for tool in remote_tools:
            remote_name = _tool_value(tool, "name")
            if not isinstance(remote_name, str) or not remote_name:
                raise MCPToolDiscoveryError("the MCP surface returned a tool without a valid name")
            if remote_name in by_name:
                raise MCPToolDiscoveryError(f"the MCP surface returned duplicate tool {remote_name!r}")
            by_name[remote_name] = tool

        registered: dict[str, RegisteredTool] = {}
        for route in TOOL_ROUTES:
            remote_tool = by_name.get(route.name)
            if remote_tool is None:
                raise MCPToolDiscoveryError(f"the MCP surface is missing required tool {route.name!r}")
            input_schema = _tool_value(remote_tool, "inputSchema")
            if not isinstance(input_schema, Mapping):
                raise MCPToolDiscoveryError(f"MCP tool {route.name!r} has an invalid input schema")
            description = _tool_value(remote_tool, "description")
            registered[route.name] = RegisteredTool(
                name=route.name,
                description=description if isinstance(description, str) else "",
                input_schema=deepcopy(dict(input_schema)),
                repairs=route.repairs,
                replay_safe=route.replay_safe,
            )
        return registered

    async def _call_once(self, registered: RegisteredTool, arguments: JsonObject) -> Any:
        if self._connection is None:
            raise MCPToolCallError("the MCP surface is not connected", tool=registered.name)
        return await self._connection.session.call_tool(registered.name, arguments)

    async def _reconnect(self) -> None:
        previous = self._connection
        self._connection = None
        self._registered.clear()
        if previous is not None:
            await previous.stack.aclose()
        self._connection, self._registered = await self._connect(attempts=1)

    def _emit_failed_event(
        self,
        registered: RegisteredTool,
        arguments: JsonObject,
        started_at: float,
        error: MCPToolCallError,
        *,
        reconnected: bool,
    ) -> None:
        self._emit_event(
            {
                "event_type": "tool_call_failed",
                "run_id": self.run_id,
                "tool": registered.name,
                "endpoint": self.url,
                "arguments": arguments,
                "duration_ms": max(0, round((time.monotonic() - started_at) * 1000)),
                "reconnected": reconnected,
                "ambiguous": error.ambiguous,
                "error": str(error),
            }
        )

    def _emit_event(self, event: Mapping[str, Any]) -> None:
        self.event_sink(
            {
                "occurred_at": datetime.now(UTC).isoformat(),
                **dict(event),
            }
        )
