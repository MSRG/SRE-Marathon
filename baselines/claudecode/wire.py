"""Claude Code's Anthropic-shaped wire, narrowed to what the metering proxy carries, and back."""

import json
from collections import Counter
from dataclasses import dataclass, field

from baselines.claudecode.errors import UnsupportedRequest

CARRIED = frozenset({"messages", "system", "tools"})
"""The request keys the proxy reads."""
TEXT_ANNOTATIONS = frozenset({"cache_control", "citations"})
TOOL_USE_KEYS = frozenset({"type", "id", "name", "input"})
TOOL_RESULT_ANNOTATIONS = frozenset({"cache_control", "is_error"})
STOP_REASONS = {
    # The proxy passes an OpenAI-wire provider's `finish_reason` through (`harness/providers.py`).
    "tool_calls": "tool_use",
    "stop": "end_turn",
    "length": "max_tokens",
    "content_filter": "refusal",
}
ERROR_TYPES = {400: "invalid_request_error", 401: "authentication_error", 429: "rate_limit_error"}


@dataclass
class Scrubbed:
    body: dict
    streamed: bool
    model: str
    dropped: Counter = field(default_factory=Counter)
    """What was removed, by key, so a reader can see it was only ever annotations."""


def scrub(body: dict) -> Scrubbed:
    """The request as the proxy will read it."""
    dropped: Counter = Counter(key for key in body if key not in CARRIED)
    system = _system(body.get("system"), dropped)
    messages = []
    for message in body.get("messages") or []:
        if not isinstance(message, dict):
            messages.append(message)
            continue
        if message.get("role") == "system":
            # An operator instruction Claude Code adds mid-conversation.
            dropped["messages.system"] += 1
            system.extend(_text_blocks(message.get("content"), dropped))
            continue
        messages.append({"role": message.get("role"), "content": _content(message.get("content"), dropped)})
    scrubbed: dict = {"messages": messages}
    if system:
        scrubbed["system"] = system
    if body.get("tools"):
        scrubbed["tools"] = [_tool(tool) for tool in body["tools"]]
    return Scrubbed(scrubbed, bool(body.get("stream")), str(body.get("model", "")), dropped)


def message_from(payload: dict, model: str, message_id: str) -> dict:
    """The proxy's answer as one Anthropic message."""
    content = []
    for block in payload.get("content") or []:
        if block.get("type") == "text":
            if block.get("text"):
                content.append({"type": "text", "text": block["text"]})
        elif block.get("type") == "tool_use":
            content.append(
                {"type": "tool_use", "id": block["id"], "name": block["name"], "input": block.get("input") or {}}
            )
    usage = payload.get("usage") or {}
    raw = payload.get("stop_reason")
    fallback = "tool_use" if any(b["type"] == "tool_use" for b in content) else "end_turn"
    return {
        "id": message_id,
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": content,
        "stop_reason": STOP_REASONS.get(raw, raw) if raw else fallback,
        "stop_sequence": None,
        "usage": {
            "input_tokens": int(usage.get("input_tokens", 0)),
            "output_tokens": int(usage.get("output_tokens", 0)),
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
        },
    }


def sse_body(message: dict) -> bytes:
    """The message as the event stream a streaming client reads: one delta per block, whole."""
    events = [
        (
            "message_start",
            {
                "type": "message_start",
                "message": {
                    **message,
                    "content": [],
                    "stop_reason": None,
                    "usage": {**message["usage"], "output_tokens": 0},
                },
            },
        )
    ]
    for index, block in enumerate(message["content"]):
        if block["type"] == "text":
            events.append(
                (
                    "content_block_start",
                    {"type": "content_block_start", "index": index, "content_block": {"type": "text", "text": ""}},
                )
            )
            events.append(
                (
                    "content_block_delta",
                    {
                        "type": "content_block_delta",
                        "index": index,
                        "delta": {"type": "text_delta", "text": block["text"]},
                    },
                )
            )
        else:
            events.append(
                (
                    "content_block_start",
                    {"type": "content_block_start", "index": index, "content_block": {**block, "input": {}}},
                )
            )
            events.append(
                (
                    "content_block_delta",
                    {
                        "type": "content_block_delta",
                        "index": index,
                        "delta": {"type": "input_json_delta", "partial_json": json.dumps(block["input"])},
                    },
                )
            )
        events.append(("content_block_stop", {"type": "content_block_stop", "index": index}))
    events.append(
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": message["stop_reason"], "stop_sequence": None},
                "usage": message["usage"],
            },
        )
    )
    events.append(("message_stop", {"type": "message_stop"}))
    return "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events).encode()


def error_body(status: int, message: str) -> dict:
    return {"type": "error", "error": {"type": ERROR_TYPES.get(status, "api_error"), "message": message}}


def _system(content: object, dropped: Counter) -> list[dict]:
    if content is None:
        return []
    return _text_blocks(content, dropped)


def _text_blocks(content: object, dropped: Counter) -> list[dict]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return _content(content, dropped) if isinstance(content, list) else [content]  # type: ignore[list-item]


def _content(content: object, dropped: Counter) -> object:
    if not isinstance(content, list):
        return content
    return [_block(block, dropped) for block in content]


def _block(block: object, dropped: Counter) -> object:
    """One block with its annotations removed."""
    if not isinstance(block, dict):
        return block
    kind = block.get("type", "text")
    if kind == "text" and isinstance(block.get("text"), str):
        return _keep(block, {"type", "text"}, TEXT_ANNOTATIONS, dropped, "text.")
    if kind == "tool_use":
        return _keep(block, TOOL_USE_KEYS, set(block) - TOOL_USE_KEYS, dropped, "tool_use.")
    if kind == "tool_result":
        kept = _keep(block, {"type", "tool_use_id", "content"}, TOOL_RESULT_ANNOTATIONS, dropped, "tool_result.")
        if isinstance(kept.get("content"), list):
            kept["content"] = [_block(item, dropped) for item in kept["content"]]
        return kept
    return block


def _keep(block: dict, keys: set[str], removable: set[str], dropped: Counter, prefix: str) -> dict:
    for key in block:
        if key in removable:
            dropped[prefix + key] += 1
    return {key: value for key, value in block.items() if key in keys or key not in removable}


def _tool(tool: object) -> object:
    """A tool the proxy reads by name, description and schema; one without a schema is Anthropic- defined, runs nowhere here, and is refused before the proxy has to guess at it."""
    if isinstance(tool, dict) and "input_schema" not in tool:
        raise UnsupportedRequest(
            f"tool {tool.get('name')!r} has no input_schema; only schema-carrying tools are offered"
        )
    return tool
