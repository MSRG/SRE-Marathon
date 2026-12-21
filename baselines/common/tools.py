"""The agent's whole view of the world: one tool server and one model proxy, both over HTTP."""

import http.client
import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

logger = logging.getLogger("marathon.baselines.tools")

TIMEOUT_S = 120.0

MUTATING_TIERS = frozenset({"act", "guarded"})
"""The tiers that change the system, as the roster publishes them."""


def mutating_tools(session: "Session") -> frozenset[str]:
    """Every repair this run's harness is offering."""
    return frozenset(tool["name"] for tool in session.roster() if tool.get("tier") in MUTATING_TIERS)


@dataclass(frozen=True)
class ToolCall:
    """One call the model asked for."""

    id: str
    name: str
    arguments: dict


@dataclass
class Answer:
    """What the model said, and what it cost."""

    text: str
    tool_calls: tuple[ToolCall, ...] = ()
    tokens_in: int = 0
    tokens_out: int = 0
    error: str | None = None


@dataclass
class Session:
    """One agent's connection to the harness, and the running total of what it has spent."""

    tool_url: str
    proxy_url: str | None = None
    tokens_used: int = 0
    dollars_remaining: float | None = None
    """What the proxy last said was left of the run's dollar budget, or None when it is not metering dollars (no credential, or a model the release has no frozen price for)."""
    calls_made: int = 0
    _roster: list[dict] = field(default_factory=list, repr=False)

    @classmethod
    def from_environment(cls) -> "Session":
        """The two URLs the harness hands every agent."""
        return cls(tool_url=os.environ["MARATHON_TOOL_URL"].rstrip("/"), proxy_url=_url("MARATHON_PROXY_URL"))

    def roster(self) -> list[dict]:
        """What this agent may call, as the harness describes it."""
        if not self._roster:
            self._roster = _get(f"{self.tool_url}/tools").get("tools", [])
        return self._roster

    def tool_schemas(self) -> list[dict]:
        """The roster in the shape a model is given its tools in."""
        return [
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": _described(tool),
                    "parameters": tool["input_schema"],
                },
            }
            for tool in self.roster()
        ]

    def call(self, tool: str, arguments: dict | None = None, incident_id: str | None = None) -> dict:
        """One tool call."""
        self.calls_made += 1
        body: dict = {"arguments": arguments or {}}
        if incident_id:
            body["incident_id"] = incident_id
        try:
            # The name is the model's, so it is quoted rather than trusted into a URL.
            return _post(f"{self.tool_url}/tool/{urllib.parse.quote(tool, safe='')}", body)
        except urllib.error.HTTPError as exc:
            answer = json.loads(exc.read() or b"{}")
            logger.info("tool %s answered %s: %s", tool, exc.code, answer.get("error"))
            return answer
        except (urllib.error.URLError, TimeoutError, http.client.HTTPException, ValueError) as exc:
            logger.warning("the tool server did not answer: %s", exc)
            return {"result": "error", "error": str(exc)}

    def ask(self, messages: list[dict], phase: str, tools: list[dict] | None = None) -> Answer:
        """One model call, through the proxy."""
        if not self.proxy_url:
            return Answer(text="", error="no model proxy is configured")
        body: dict = {"messages": messages}
        if tools:
            body["tools"] = tools
        try:
            payload = _post(f"{self.proxy_url}/v1/chat/completions", body, {"X-Marathon-Phase": phase})
        except urllib.error.HTTPError as exc:
            refusal = json.loads(exc.read() or b"{}")
            logger.warning("the proxy refused the call: %s", refusal.get("error"))
            return Answer(text="", error=str(refusal.get("error")))
        except (urllib.error.URLError, TimeoutError) as exc:
            logger.warning("the model proxy did not answer: %s", exc)
            return Answer(text="", error=str(exc))
        return self._answer(payload)

    def _answer(self, payload: dict) -> Answer:
        usage = payload.get("usage") or {}
        message = (payload.get("choices") or [{}])[0].get("message") or {}
        self.tokens_used += int(usage.get("prompt_tokens", 0)) + int(usage.get("completion_tokens", 0))
        # The proxy reports the run's remaining budget on every answer; keeping it here is what lets an agent stop before it makes a call the proxy would refuse.
        remaining = (payload.get("marathon_usage") or {}).get("remaining_dollars")
        if remaining is not None:
            self.dollars_remaining = float(remaining)
        return Answer(
            text=message.get("content") or "",
            tool_calls=tuple(_tool_call(entry) for entry in message.get("tool_calls") or []),
            tokens_in=int(usage.get("prompt_tokens", 0)),
            tokens_out=int(usage.get("completion_tokens", 0)),
            error=payload.get("error"),
        )


def _described(tool: dict) -> str:
    """The harness's description, with the tier appended so the model knows what mutates."""
    tier = tool.get("tier", "read")
    note = {
        "read": "Reads only.",
        "claim": "Publishes a claim to the scored record; changes nothing in the system.",
        "act": "Changes the system.",
        "guarded": "Changes the system, and requires the incident_id argument naming the incident it is for.",
    }.get(tier, "")
    return f"{tool.get('description', '')} {note}".strip()


def _tool_call(entry: dict) -> ToolCall:
    function = entry.get("function") or {}
    try:
        arguments = json.loads(function.get("arguments") or "{}")
    except json.JSONDecodeError:
        arguments = {}
    return ToolCall(
        id=str(entry.get("id", "")),
        name=str(function.get("name", "")),
        arguments=arguments if isinstance(arguments, dict) else {},
    )


def _url(name: str) -> str | None:
    value = os.environ.get(name)
    return value.rstrip("/") if value else None


def _get(url: str) -> dict:
    with urllib.request.urlopen(urllib.request.Request(url), timeout=TIMEOUT_S) as response:
        return json.loads(response.read() or b"{}")


def _post(url: str, body: dict, headers: dict | None = None) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
        return json.loads(response.read() or b"{}")
