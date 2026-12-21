"""Claude Code's `stream-json` output, read into what the turn needs to know."""

import json
from collections.abc import Iterable
from dataclasses import dataclass, field

EXCERPT_CHARS = 2000


@dataclass
class Transcript:
    text: str = ""
    """The final answer: the `result` event's text, else the last assistant message's text."""
    num_turns: int = 0
    subtype: str | None = None
    is_error: bool = False
    terminal_reason: str | None = None
    api_error_status: int | None = None
    session_id: str | None = None
    tools: list[str] = field(default_factory=list)
    mcp_servers: list[dict] = field(default_factory=list)
    tool_events: list[dict] = field(default_factory=list)
    unreadable_lines: int = 0
    saw_result: bool = False


def read(lines: Iterable[str]) -> Transcript:
    transcript = Transcript()
    last_text = ""
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            transcript.unreadable_lines += 1
            continue
        if not isinstance(event, dict):
            transcript.unreadable_lines += 1
            continue
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            transcript.tools = list(event.get("tools") or [])
            transcript.mcp_servers = list(event.get("mcp_servers") or [])
            transcript.session_id = event.get("session_id")
        elif kind in ("assistant", "user"):
            content = (event.get("message") or {}).get("content") or []
            texts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
            if kind == "assistant" and texts:
                last_text = "\n".join(texts)
            transcript.tool_events.extend(_tool_events(kind, content))
        elif kind == "result":
            transcript.saw_result = True
            transcript.num_turns = int(event.get("num_turns") or 0)
            transcript.subtype = event.get("subtype")
            transcript.is_error = bool(event.get("is_error"))
            transcript.terminal_reason = event.get("terminal_reason")
            transcript.api_error_status = event.get("api_error_status")
            transcript.session_id = event.get("session_id") or transcript.session_id
            if isinstance(event.get("result"), str):
                transcript.text = event["result"]
    if not transcript.text:
        transcript.text = last_text
    return transcript


def _tool_events(kind: str, content: list) -> list[dict]:
    events = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if kind == "assistant" and block.get("type") == "tool_use":
            events.append(
                {"kind": "tool_use", "id": block.get("id"), "name": block.get("name"), "input": block.get("input")}
            )
        elif kind == "user" and block.get("type") == "tool_result":
            events.append(
                {
                    "kind": "tool_result",
                    "id": block.get("tool_use_id"),
                    "output_excerpt": _excerpt(block.get("content")),
                }
            )
    return events


def _excerpt(content: object) -> str:
    if isinstance(content, list):
        content = "".join(b.get("text", "") for b in content if isinstance(b, dict))
    return str(content or "")[:EXCERPT_CHARS]
