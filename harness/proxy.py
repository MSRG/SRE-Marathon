"""Proxy model calls with credential isolation, metering, and budget limits."""

import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import replace
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Literal

from harness.errors import EpisodeError, UntranslatableCall
from harness.providers import (
    Block,
    Message,
    ModelAnswer,
    ModelCall,
    Pricing,
    ProviderSettings,
    Text,
    ToolDefinition,
    ToolResult,
    ToolUse,
    answer_from,
    request_for,
)
from harness.providers import settings_from_env as provider_settings_from_env
from harness.recorder import Recorder
from harness.trajectory import TrajectoryLog
from harness.trajectory import path_beside as trajectory_path_beside
from scoring.records import LlmCall

logger = logging.getLogger("marathon.harness.proxy")

PHASE_HEADER = "X-Marathon-Phase"
MESSAGES_PATH = "/v1/messages"
COMPLETIONS_PATH = "/v1/chat/completions"
RESPONSES_PATH = "/v1/responses"
MODELS_PATH = "/v1/models"
UPSTREAM_TIMEOUT_S = 180.0
STUB_OUTPUT_TOKENS = 64
CANONICAL_ROLES = frozenset({"user", "assistant"})
TEXT_BLOCK_KEYS = frozenset({"type", "text"})
TOOL_USE_BLOCK_KEYS = frozenset({"type", "id", "name", "input"})
TOOL_RESULT_BLOCK_KEYS = frozenset({"type", "tool_use_id", "content"})
DEFAULT_PROVIDER = "bedrock"

Surface = Literal["messages", "completions", "responses"]
RESPONSES_TEXT_PARTS = frozenset({"input_text", "output_text"})


def settings_from_env() -> ProviderSettings | None:
    """Read the pinned backend from the environment, or None when no credential is configured."""
    provider = os.environ.get("MARATHON_PROVIDER", DEFAULT_PROVIDER)
    return provider_settings_from_env(dict(os.environ), provider, os.environ.get("MARATHON_MODEL_ID"))


class MeteringProxy:
    """Forwards one model call, records what it cost, and refuses once the budget is spent."""

    def __init__(
        self,
        recorder: Recorder,
        *,
        settings: ProviderSettings | None = None,
        dollar_budget: float = 20.0,
    ) -> None:
        if dollar_budget <= 0:
            raise ValueError("dollar_budget must be greater than zero")
        self._recorder = recorder
        self._settings = settings
        self._dollar_budget = dollar_budget
        self._dollars_spent = 0.0
        self._lock = threading.Lock()
        self._tick = 0
        self._reasoning_before_call: dict[str, tuple[dict, ...]] = {}
        self._trajectory = TrajectoryLog(trajectory_path_beside(recorder.path))

    @property
    def mode(self) -> str:
        """``upstream`` only when a provider is configured. A missing credential stays ``stub``."""
        return "upstream" if self._settings else "stub"

    def set_tick(self, tick: int) -> None:
        """Which tick the calls from here belong to, for the trajectory log alone."""
        with self._lock:
            self._tick = tick

    def call(self, body: dict, phase: str | None, surface: Surface = "messages") -> tuple[int, dict]:
        """Answer one model call, metering it into the bundle."""
        started = time.monotonic()
        translate, shape = SURFACES[surface]
        try:
            request = translate(body)
        except UntranslatableCall as exc:
            return self.refuse(str(exc), phase, surface, body)

        reserved = 0.0
        if self._settings is None:
            # No credential: the stub answers, and nothing is billed. An evaluated run has settings.
            status, answer = 200, _stub_answer(request)
        else:
            reserved, refusal = self._reserve(request)
            if refusal:
                return self.refuse(refusal, phase, surface, body)
            try:
                status, answer = self._forward(request)
            except Exception:
                self._release(reserved)
                raise

        metering = self.mode if status == 200 else "failed"
        ts_s, cost = self._meter(
            tokens_in=answer.tokens_in,
            tokens_out=answer.tokens_out,
            cached_tokens=answer.cached_tokens,
            latency_s=time.monotonic() - started,
            phase=phase,
            # A call the provider never answered produced no token counts, and saying "upstream" would make it indistinguishable from a free successful one.
            metering=metering,
            reserved=reserved,
        )
        self._trace(ts_s, body, answer, phase, metering)
        payload = shape(answer, body)
        payload["marathon_usage"] = self._budget_metadata(cost)
        return status, payload

    @property
    def pinned_model(self) -> str:
        """What the agent is told when it asks which model it is talking to."""
        return self._settings.qualified_model if self._settings else "stub"

    def refuse(
        self, reason: str, phase: str | None, surface: Surface = "messages", body: dict | None = None
    ) -> tuple[int, dict]:
        """Answer 400 to a call the proxy will not make, and meter the attempt."""
        logger.warning("refused a model call: %s", reason)
        answer = ModelAnswer(text="", tokens_in=0, tokens_out=0, error=reason)
        ts_s, cost = self._meter(tokens_in=0, tokens_out=0, latency_s=0.0, phase=phase, metering="failed")
        self._trace(ts_s, body, answer, phase, "failed")
        payload = SURFACES[surface][1](answer, body)
        payload["marathon_usage"] = self._budget_metadata(cost)
        return 400, payload

    def _meter(
        self,
        *,
        tokens_in: int,
        tokens_out: int,
        latency_s: float,
        phase: str | None,
        metering: Literal["upstream", "stub", "failed"],
        reserved: float = 0.0,
        cached_tokens: int = 0,
    ) -> tuple[float, float | None]:
        """Write the record that says a call happened, and replace any pre-hold with the real cost."""
        dollars = self._settings.cost(tokens_in, tokens_out, cached_tokens) if self._settings else None
        if dollars is not None:
            dollars = round(dollars, 8)
        with self._lock:
            record = self._recorder.append(
                lambda ts: LlmCall(
                    ts_s=ts,
                    tokens_in=tokens_in,
                    tokens_out=tokens_out,
                    dollars=dollars,
                    latency_s=round(latency_s, 6),
                    phase=phase,
                    model=self._settings.qualified_model if self._settings else None,
                    metering=metering,
                )
            )
            # The hold was the most this call could cost. The provider's own usage is what was spent.
            self._dollars_spent -= reserved
            if dollars is not None:
                self._dollars_spent += dollars
        logger.info("metered a %s model call: %d in, %d out", metering, tokens_in, tokens_out)
        return record.ts_s, dollars

    def _reserve(self, call: ModelCall) -> tuple[float, str | None]:
        """Hold this call's maximum cost, or refuse before the upstream request is sent.

        An unpriced model is refused on this path. The stub, which has no settings, never reaches
        here, so a debug run without a credential still answers. A hold that would pass the dollar
        budget refuses the call and leaves the budget unchanged.
        """
        settings = self._settings
        pricing = settings.pricing if settings else None
        if settings is None or pricing is None:
            model = settings.qualified_model if settings else "stub"
            return 0.0, (
                f"{model} has no frozen price; an evaluated call is refused so the dollar budget cannot stay unchanged"
            )
        hold = _max_call_dollars(call, settings, pricing)
        with self._lock:
            if self._dollars_spent >= self._dollar_budget or self._dollars_spent + hold > self._dollar_budget:
                return 0.0, f"dollar budget of {self._dollar_budget} cannot cover this call"
            self._dollars_spent += hold
        return hold, None

    def _release(self, reserved: float) -> None:
        """Drop a hold when the upstream call raised before it could be metered."""
        if not reserved:
            return
        with self._lock:
            self._dollars_spent -= reserved

    def _over_budget(self) -> bool:
        """Whether the run has spent its dollar budget."""
        with self._lock:
            return self._dollars_spent >= self._dollar_budget

    def _budget_metadata(self, call_dollars: float | None) -> dict:
        """Return cost facts without exposing the provider, model, or credential."""
        with self._lock:
            spent = round(self._dollars_spent, 8) if call_dollars is not None else None
            remaining = round(max(0.0, self._dollar_budget - self._dollars_spent), 8) if spent is not None else None
        return {
            "call_dollars": call_dollars,
            "run_dollars": spent,
            "remaining_dollars": remaining,
            "dollar_budget": self._dollar_budget,
        }

    def _trace(
        self,
        ts_s: float,
        body: dict | None,
        answer: ModelAnswer,
        phase: str | None,
        metering: Literal["upstream", "stub", "failed"],
    ) -> None:
        """Write what was asked and what came back, beside the bundle and outside it."""
        self._trajectory.write(
            {
                "ts_s": ts_s,
                "tick": self._tick,
                "phase": phase,
                "model": self._settings.qualified_model if self._settings else None,
                "metering": metering,
                "request": body,
                "response": {
                    "text": answer.text,
                    "tool_calls": [
                        {"id": use.id, "name": use.name, "arguments": use.arguments} for use in answer.tool_uses
                    ],
                    "stop_reason": answer.stop_reason,
                    "tokens_in": answer.tokens_in,
                    "tokens_out": answer.tokens_out,
                    "error": answer.error,
                },
            }
        )

    def _forward(self, call: ModelCall) -> tuple[int, ModelAnswer]:
        """Answer from the provider."""
        if self._settings.provider.wire == "openai-responses":
            # Clients on all three surfaces replay tool IDs. Keep the provider's opaque reasoning
            # in this episode's proxy so the clients do not need to carry provider-specific items.
            with self._lock:
                replay = {
                    block.id: self._reasoning_before_call[block.id]
                    for turn in call.messages
                    for block in turn.blocks
                    if isinstance(block, ToolUse) and block.id in self._reasoning_before_call
                }
            call = replace(call, reasoning_before_call=replay)
        try:
            payload = post_json(self._settings, call)
        except urllib.error.HTTPError as exc:
            logger.warning("upstream refused the call: %s", exc)
            return exc.code, ModelAnswer(text="", tokens_in=0, tokens_out=0, error=str(exc))
        except (OSError, TimeoutError, HTTPException, json.JSONDecodeError) as exc:
            # OSError covers URLError.
            logger.warning("upstream did not answer usably: %s", exc)
            return 502, ModelAnswer(text="", tokens_in=0, tokens_out=0, error=str(exc))
        answer = answer_from(self._settings.provider.wire, payload)
        if answer.reasoning_before_call:
            with self._lock:
                self._reasoning_before_call.update(answer.reasoning_before_call)
        if not answer.text and answer.tokens_out:
            # Billed output tokens with no answer in them: the cap was spent on reasoning, or the model returned only a tool use.
            logger.warning("upstream answered with no text (stop reason %s)", answer.stop_reason)
        return 200, answer


def post_json(settings: ProviderSettings, call: ModelCall) -> dict:
    """Send one call to the pinned provider and return its answer as parsed JSON."""
    body, headers = request_for(settings, call)
    request = urllib.request.Request(settings.url, data=json.dumps(body).encode(), headers=headers)
    with urllib.request.urlopen(request, timeout=UPSTREAM_TIMEOUT_S) as response:
        return json.loads(response.read())


def _messages_payload(answer: ModelAnswer, _body: dict | None = None) -> dict:
    """The answer in the Anthropic message shape, whether or not there was one."""
    content: list[dict] = [{"type": "text", "text": answer.text}]
    content += [
        {"type": "tool_use", "id": use.id, "name": use.name, "input": use.arguments} for use in answer.tool_uses
    ]
    payload: dict = {
        "content": content,
        "usage": {"input_tokens": answer.tokens_in, "output_tokens": answer.tokens_out},
        "stop_reason": {"tool_calls": "tool_use", "length": "max_tokens", "stop": "end_turn"}.get(
            answer.stop_reason, answer.stop_reason
        ),
    }
    if answer.error:
        payload["error"] = answer.error
    return payload


def _completions_payload(answer: ModelAnswer, _body: dict | None = None) -> dict:
    """The same answer in the OpenAI chat shape, for the clients that speak only that one."""
    message: dict = {"role": "assistant", "content": answer.text or None}
    if answer.tool_uses:
        message["tool_calls"] = [
            {
                "id": use.id,
                "type": "function",
                "function": {"name": use.name, "arguments": json.dumps(use.arguments)},
            }
            for use in answer.tool_uses
        ]
    payload: dict = {
        "object": "chat.completion",
        "choices": [{"index": 0, "message": message, "finish_reason": answer.stop_reason}],
        "usage": {
            "prompt_tokens": answer.tokens_in,
            "completion_tokens": answer.tokens_out,
            "total_tokens": answer.tokens_in + answer.tokens_out,
        },
    }
    if answer.error:
        payload["error"] = answer.error
    return payload


def _openai_request(body: dict) -> ModelCall:
    """Translate an OpenAI-shaped call into the proxy's own shape, or refuse to make it."""
    _refuse_streaming(body)
    messages = body.get("messages", [])
    if not isinstance(messages, list):
        raise UntranslatableCall(f"messages must be a list, not {type(messages).__name__}")

    system: list[str] = []
    turns: list[Message] = []
    for message in messages:
        if not isinstance(message, dict):
            raise UntranslatableCall(f"a message must be an object, not {type(message).__name__}")
        role = message.get("role", "user")
        if role == "system":
            system.append(_openai_text(message.get("content")))
        elif role == "tool":
            tool_call_id = str(message.get("tool_call_id", ""))
            blocks: tuple[Block, ...] = (
                ToolResult(tool_use_id=tool_call_id, text=_openai_text(message.get("content"))),
            )
            turns.append(Message(role="user", blocks=blocks))
        elif role in CANONICAL_ROLES:
            turns.append(Message(role=role, blocks=tuple(_openai_blocks(message))))
        else:
            raise UntranslatableCall(f"unsupported role: {role!r}")

    return ModelCall(
        messages=tuple(turns),
        system=tuple(system),
        tools=tuple(_openai_tool_definition(tool) for tool in body.get("tools") or []),
    )


def _openai_blocks(message: dict) -> list[Block]:
    """One user or assistant turn: its text, then any tool calls it asked for."""
    content = message.get("content")
    blocks: list[Block] = [Text(_openai_text(content))] if content else []
    for tool_call in message.get("tool_calls") or []:
        if not isinstance(tool_call, dict):
            raise UntranslatableCall(f"a tool call must be an object, not {type(tool_call).__name__}")
        function = tool_call.get("function")
        if not isinstance(function, dict) or not isinstance(function.get("name"), str):
            raise UntranslatableCall(f"a tool call must carry a named function; got {sorted(tool_call)}")
        blocks.append(
            ToolUse(
                id=str(tool_call.get("id", "")),
                name=function["name"],
                arguments=_openai_arguments(function.get("arguments")),
            )
        )
    return blocks


def _openai_arguments(raw: object) -> dict:
    """A tool call's arguments."""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        raise UntranslatableCall(f"tool call arguments must be JSON, not {type(raw).__name__}")
    try:
        arguments = json.loads(raw or "{}")
    except json.JSONDecodeError as exc:
        raise UntranslatableCall(f"tool call arguments are not JSON: {exc}") from exc
    if not isinstance(arguments, dict):
        raise UntranslatableCall(f"tool call arguments must be an object, not {type(arguments).__name__}")
    return arguments


def _openai_text(content: object) -> str:
    """Message text, which this wire allows as a string or as text parts."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(_only_text(block) for block in _canonical_blocks(content))
    raise UntranslatableCall(f"content must be a string or a list of parts, not {type(content).__name__}")


def _openai_tool_definition(tool: object) -> ToolDefinition:
    if not isinstance(tool, dict):
        raise UntranslatableCall(f"a tool must be an object, not {type(tool).__name__}")
    function = tool.get("function")
    if not isinstance(function, dict) or not isinstance(function.get("name"), str):
        raise UntranslatableCall(f"a tool must carry a named function; got {sorted(tool)}")
    schema = function.get("parameters")
    if not isinstance(schema, dict):
        raise UntranslatableCall(f"tool {function['name']!r} must carry a parameters schema")
    return ToolDefinition(name=function["name"], description=str(function.get("description", "")), schema=schema)


def _responses_request(body: dict) -> ModelCall:
    """Translate an OpenAI Responses call into the proxy's own shape, or refuse to make it."""
    instructions = body.get("instructions", "")
    if not isinstance(instructions, str):
        raise UntranslatableCall(f"instructions must be a string, not {type(instructions).__name__}")
    raw_input = body.get("input", [])
    if isinstance(raw_input, str):
        raw_input = [{"type": "message", "role": "user", "content": raw_input}]
    if not isinstance(raw_input, list):
        raise UntranslatableCall(f"input must be a list of items, not {type(raw_input).__name__}")

    system: list[str] = [instructions] if instructions else []
    turns: list[Message] = []
    for item in raw_input:
        if not isinstance(item, dict):
            raise UntranslatableCall(f"an input item must be an object, not {type(item).__name__}")
        kind = item.get("type", "message")
        if kind == "message":
            role = item.get("role", "user")
            text = _responses_text(item.get("content"))
            if role in ("system", "developer"):
                system.append(text)
            elif role in CANONICAL_ROLES:
                turns.append(Message(role=role, blocks=(Text(text),)))
            else:
                raise UntranslatableCall(f"unsupported role: {role!r}")
        elif kind == "function_call":
            name = item.get("name")
            if not isinstance(name, str):
                raise UntranslatableCall(f"a function_call must carry a name; got {sorted(item)}")
            if item.get("namespace"):
                name = _flat_name(str(item["namespace"]), name)
            use = ToolUse(
                id=str(item.get("call_id", "")), name=name, arguments=_openai_arguments(item.get("arguments"))
            )
            turns.append(Message(role="assistant", blocks=(use,)))
        elif kind == "function_call_output":
            result = ToolResult(tool_use_id=str(item.get("call_id", "")), text=_responses_text(item.get("output")))
            turns.append(Message(role="user", blocks=(result,)))
        elif kind != "reasoning":
            raise UntranslatableCall(f"unsupported input item type: {kind!r}")

    tools = [definition for tool in body.get("tools") or [] for definition in _responses_tool_definitions(tool)]
    return ModelCall(messages=tuple(turns), system=tuple(system), tools=tuple(tools))


def _responses_text(content: object) -> str:
    """An item's text: a string, or text parts."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        raise UntranslatableCall(f"content must be a string or a list of parts, not {type(content).__name__}")
    parts: list[str] = []
    for part in content:
        if not isinstance(part, dict) or part.get("type") not in RESPONSES_TEXT_PARTS:
            kind = part.get("type") if isinstance(part, dict) else type(part).__name__
            raise UntranslatableCall(f"only text parts are forwarded; got a part of type {kind!r}")
        text = part.get("text")
        if not isinstance(text, str):
            raise UntranslatableCall("a text part must carry a string")
        parts.append(text)
    return "".join(parts)


def _responses_tool_definitions(tool: object, namespace: str = "") -> list[ToolDefinition]:
    """A function tool, or a namespace of them flattened."""
    if not isinstance(tool, dict):
        raise UntranslatableCall(f"a tool must be an object, not {type(tool).__name__}")
    kind = tool.get("type")
    if kind == "namespace" and not namespace:
        space, nested = tool.get("name"), tool.get("tools")
        if not isinstance(space, str) or not isinstance(nested, list):
            raise UntranslatableCall(f"a namespace must carry a name and a list of tools; got {sorted(tool)}")
        return [definition for entry in nested for definition in _responses_tool_definitions(entry, space)]
    if kind != "function":
        raise UntranslatableCall(f"only function tools are forwarded; got a tool of type {kind!r}")
    name, schema = tool.get("name"), tool.get("parameters")
    if not isinstance(name, str) or not isinstance(schema, dict):
        raise UntranslatableCall(f"a function tool must carry a name and a parameters schema; got {sorted(tool)}")
    flat = _flat_name(namespace, name) if namespace else name
    return [ToolDefinition(name=flat, description=str(tool.get("description", "")), schema=schema)]


def _flat_name(namespace: str, name: str) -> str:
    return f"{namespace}__{name}"


def _namespaced_names(body: dict | None) -> dict[str, tuple[str, str]]:
    """The flattened names a request's namespaces produced, back to (namespace, tool)."""
    names: dict[str, tuple[str, str]] = {}
    for tool in (body or {}).get("tools") or []:
        if isinstance(tool, dict) and tool.get("type") == "namespace" and isinstance(tool.get("tools"), list):
            for entry in tool["tools"]:
                if isinstance(entry, dict) and isinstance(entry.get("name"), str):
                    names[_flat_name(str(tool.get("name")), entry["name"])] = (str(tool.get("name")), entry["name"])
    return names


def _responses_payload(answer: ModelAnswer, body: dict | None = None) -> dict:
    """The answer as one Responses object: a message item for the text, one function_call item per tool use, and the usage figures the metering was read from."""
    number = uuid.uuid4().hex[:12]
    namespaced = _namespaced_names(body)
    output: list[dict] = []
    if answer.text:
        output.append(
            {
                "type": "message",
                "id": f"msg_{number}",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": answer.text, "annotations": []}],
            }
        )
    for index, use in enumerate(answer.tool_uses):
        namespace, name = namespaced.get(use.name, ("", use.name))
        item: dict = {
            "type": "function_call",
            "id": f"fc_{number}_{index}",
            "call_id": use.id,
            "name": name,
            "arguments": json.dumps(use.arguments),
            "status": "completed",
        }
        if namespace:
            item["namespace"] = namespace
        output.append(item)
    payload: dict = {
        "id": f"resp_{number}",
        "object": "response",
        "status": "failed" if answer.error else "completed",
        "output": output,
        "usage": {
            "input_tokens": answer.tokens_in,
            "input_tokens_details": {"cached_tokens": answer.cached_tokens},
            "output_tokens": answer.tokens_out,
            "output_tokens_details": {"reasoning_tokens": answer.reasoning_tokens},
            "total_tokens": answer.tokens_in + answer.tokens_out,
        },
    }
    if answer.incomplete_reason:
        payload["status"] = "incomplete"
        payload["incomplete_details"] = {"reason": answer.incomplete_reason}
    elif answer.error:
        payload["error"] = {"type": "marathon_refusal", "message": answer.error}
    return payload


def _responses_events(payload: dict) -> list[dict]:
    """A whole, already metered Responses object as the event sequence a streaming client reads."""
    return [
        {"type": "response.created", "response": {"id": payload["id"]}},
        *({"type": "response.output_item.done", "item": item} for item in payload["output"]),
        {"type": f"response.{payload['status']}", "response": payload},
    ]


def _failure(reason: str) -> dict:
    """The answer to a call the proxy refused, in the same shape a failed upstream call returns."""
    return _messages_payload(ModelAnswer(text="", tokens_in=0, tokens_out=0, error=reason))


def _canonical_request(body: dict) -> ModelCall:
    """Translate an Anthropic-shaped call into the proxy's own shape, or refuse to make it."""
    _refuse_streaming(body)
    messages = body.get("messages", [])
    if not isinstance(messages, list):
        raise UntranslatableCall(f"messages must be a list, not {type(messages).__name__}")
    return ModelCall(
        messages=tuple(_canonical_message(message) for message in messages),
        system=tuple(_system_text(body["system"])) if body.get("system") else (),
        tools=tuple(_tool_definition(tool) for tool in body.get("tools") or []),
    )


def _canonical_message(message: dict) -> Message:
    """One turn, under the two roles every provider agrees on."""
    if not isinstance(message, dict):
        raise UntranslatableCall(f"a message must be an object, not {type(message).__name__}")
    role = message.get("role", "user")
    if role not in CANONICAL_ROLES:
        raise UntranslatableCall(f"unsupported role: {role!r}")
    return Message(role=role, blocks=tuple(_canonical_blocks(message.get("content", ""))))


def _canonical_blocks(content: object) -> list[Block]:
    """A message body, as the blocks the model is asked to read."""
    if isinstance(content, str):
        return [Text(content)]
    if not isinstance(content, list):
        raise UntranslatableCall(f"content must be a string or a list of blocks, not {type(content).__name__}")
    return [_canonical_block(block) for block in content]


def _system_text(content: object) -> list[str]:
    """A system prompt."""
    return [_only_text(block) for block in _canonical_blocks(content)]


def _only_text(block: Block) -> str:
    if not isinstance(block, Text):
        raise UntranslatableCall("a system prompt carries text only")
    return block.text


def _canonical_block(block: object) -> Block:
    """One content block."""
    if not isinstance(block, dict):
        raise UntranslatableCall(f"a content block must be an object, not {type(block).__name__}")
    kind = block.get("type", "text")
    if kind == "text":
        text = block.get("text")
        if not isinstance(text, str) or not TEXT_BLOCK_KEYS.issuperset(block):
            raise UntranslatableCall(f"only text blocks are forwarded, and this block has keys {sorted(block)}")
        return Text(text)
    if kind == "tool_use":
        if not TOOL_USE_BLOCK_KEYS.issuperset(block) or not isinstance(block.get("input"), dict):
            raise UntranslatableCall(f"a tool_use block must be id, name and a typed input; got {sorted(block)}")
        return ToolUse(id=str(block.get("id", "")), name=str(block.get("name", "")), arguments=block["input"])
    if kind == "tool_result":
        if not TOOL_RESULT_BLOCK_KEYS.issuperset(block):
            raise UntranslatableCall(f"a tool_result block must be tool_use_id and content; got {sorted(block)}")
        return ToolResult(tool_use_id=str(block.get("tool_use_id", "")), text=_result_text(block.get("content")))
    raise UntranslatableCall(f"unsupported content block type: {kind!r}")


def _result_text(content: object) -> str:
    """What a tool answered, as one string."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(_only_text(block) for block in _canonical_blocks(content))
    raise UntranslatableCall(f"a tool result must be a string or text blocks, not {type(content).__name__}")


def _tool_definition(tool: object) -> ToolDefinition:
    """One tool the agent offers the model."""
    if not isinstance(tool, dict):
        raise UntranslatableCall(f"a tool must be an object, not {type(tool).__name__}")
    name, schema = tool.get("name"), tool.get("input_schema")
    if not isinstance(name, str) or not isinstance(schema, dict):
        raise UntranslatableCall(f"a tool must carry a name and an input_schema; got {sorted(tool)}")
    return ToolDefinition(name=name, description=str(tool.get("description", "")), schema=schema)


def _refuse_streaming(body: dict) -> None:
    """Metering reads the provider's own usage figures once, at the end of a call."""
    if body.get("stream"):
        raise UntranslatableCall("this proxy does not stream; every call is metered once, whole")


def preflight_upstream(settings: ProviderSettings) -> None:
    """Prove the credential and the model answer, before the run spends any cluster time."""
    call = ModelCall(messages=(Message(role="user", blocks=(Text("Reply with the single word: pong."),)),))
    try:
        payload = post_json(settings, call)
    except urllib.error.HTTPError as exc:
        raise EpisodeError(f"{settings.provider.name} refused the preflight call to {settings.model}: {exc}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise EpisodeError(f"{settings.provider.name} was unreachable at {settings.url}: {exc}") from exc
    except json.JSONDecodeError as exc:
        # A 200 with a non-JSON body (a captive portal, a misconfigured gateway) would otherwise escape as a raw traceback rather than a run-stopping EpisodeError.
        raise EpisodeError(f"{settings.provider.name} did not return JSON at {settings.url}: {exc}") from exc
    answer = answer_from(settings.provider.wire, payload)
    if settings.provider.wire == "openai-responses" and (answer.error or not answer.text.strip()):
        raise EpisodeError(f"{settings.qualified_model} failed preflight: {answer.error or 'empty response'}")
    logger.info(
        "upstream preflight: %s answered, %s in / %s out",
        settings.qualified_model,
        answer.tokens_in,
        answer.tokens_out,
    )


SURFACES: dict[str, tuple[Callable[[dict], ModelCall], Callable[[ModelAnswer, dict | None], dict]]] = {
    "messages": (_canonical_request, _messages_payload),
    "completions": (_openai_request, _completions_payload),
    "responses": (_responses_request, _responses_payload),
}
"""The three shapes an agent may write and read."""


def _max_call_dollars(call: ModelCall, settings: ProviderSettings, pricing: Pricing) -> float:
    """The most this call can cost before the provider answers.

    The upstream request carries the proxy's output cap, so the hold uses that cap. Input is
    charged per character of the translated call, which is above a token count. After the call,
    the hold is replaced by the provider's own usage.
    """
    parts = list(call.system)
    for message in call.messages:
        for block in message.blocks:
            if isinstance(block, (Text, ToolResult)):
                parts.append(block.text)
            elif isinstance(block, ToolUse):
                parts.append(block.name)
                parts.append(json.dumps(block.arguments, sort_keys=True))
    for tool in call.tools:
        parts.append(tool.name)
        parts.append(tool.description)
        parts.append(json.dumps(tool.schema, sort_keys=True))
    input_tokens = len("".join(parts))
    return round(input_tokens * pricing.input_tokens + settings.max_output_tokens * pricing.output_tokens, 8)


def _stub_answer(call: ModelCall) -> ModelAnswer:
    """A deterministic answer whose token counts follow the size of the translated call."""
    prompt = json.dumps([[message.role, *message.texts] for message in call.messages])
    return ModelAnswer(
        text="stub upstream: no provider credential was configured",
        tokens_in=max(1, len(prompt) // 4),
        tokens_out=STUB_OUTPUT_TOKENS,
        stop_reason="end_turn",
    )


def _parse(raw: bytes) -> dict:
    """The request body as a JSON object, or a refusal — never a handler thread that raised."""
    try:
        body = json.loads(raw or b"{}")
    except json.JSONDecodeError as exc:
        raise UntranslatableCall(f"the request body is not JSON: {exc}") from exc
    if not isinstance(body, dict):
        raise UntranslatableCall(f"the request body must be a JSON object, not {type(body).__name__}")
    return body


def serve(proxy: MeteringProxy, port: int = 0) -> tuple[ThreadingHTTPServer, str]:
    """Start the proxy on localhost and return it with its base URL."""

    surfaces: dict[str, Surface] = {
        MESSAGES_PATH: "messages",
        COMPLETIONS_PATH: "completions",
        RESPONSES_PATH: "responses",
    }

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 — the stdlib's naming
            surface = surfaces.get(self.path)
            if surface is None:
                # Nothing was asked of a model here, so there is no attempt to meter.
                self._reply(404, {"error": f"no such path: {self.path}"})
                return
            phase = self.headers.get(PHASE_HEADER)
            length = int(self.headers.get("Content-Length", 0))
            body: dict | None = None
            try:
                body = _parse(self.rfile.read(length))
            except UntranslatableCall as exc:
                status, payload = proxy.refuse(str(exc), phase, surface)
            else:
                status, payload = proxy.call(body, phase, surface)
            if surface == "responses" and status == 200 and body and body.get("stream"):
                # The provider was asked once and answered whole; the client asked for events and is told the same answer in that order.
                self._reply_events(_responses_events(payload))
                return
            self._reply(status, payload)

        def do_GET(self) -> None:  # noqa: N802 — the stdlib's naming
            """The model list, which OpenAI-compatible clients probe before their first call."""
            if self.path != MODELS_PATH:
                self._reply(404, {"error": f"no such path: {self.path}"})
                return
            model = proxy.pinned_model
            self._reply(200, {"object": "list", "data": [{"id": model, "object": "model", "owned_by": "marathon"}]})

        def _reply(self, status: int, payload: dict) -> None:
            self._send(status, "application/json", json.dumps(payload).encode())

        def _reply_events(self, events: list[dict]) -> None:
            frames = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)
            self._send(200, "text/event-stream", frames.encode())

        def _send(self, status: int, content_type: str, encoded: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, *args) -> None:
            """The metered records are the log of model traffic."""

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"
