"""Define model pricing and translate provider requests and responses."""

import json
from dataclasses import dataclass, field, replace
from typing import Literal

from harness.errors import UntranslatableCall

Wire = Literal["anthropic-messages", "openai-chat", "openai-responses", "bedrock-converse"]
ASTRA_MODEL = "gpt-6.3-astra"
ASTRA_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
OPENAI_EFFORTS = ASTRA_EFFORTS | {"none", "minimal"}

DEFAULT_MAX_OUTPUT_TOKENS = 8192
"""Output cap per call."""

ANTHROPIC_VERSION = "2023-06-01"
BEDROCK_DEFAULT_REGION = "us-east-1"
BEDROCK_DEFAULT_MODEL = "moonshotai.kimi-k2.5"


@dataclass(frozen=True)
class Pricing:
    """Dollars per token, by direction."""

    input_tokens: float
    output_tokens: float


def _per_million(input_dollars: float, output_dollars: float) -> Pricing:
    """Published rates are quoted per million tokens; metering is per token."""
    return Pricing(input_tokens=input_dollars / 1e6, output_tokens=output_dollars / 1e6)


PRICING: dict[str, Pricing] = {
    # Claude API base rates: https://platform.claude.com/docs/en/about-claude/pricing
    "anthropic:claude-opus-5": _per_million(5.00, 25.00),
    "anthropic:claude-sonnet-5": _per_million(2.00, 10.00),
    "anthropic:claude-haiku-4-5": _per_million(1.00, 5.00),
    "anthropic:claude-fable-5": _per_million(10.00, 50.00),
    # OpenAI Standard short-context rates: https://developers.openai.com/api/docs/pricing
    f"openai:{ASTRA_MODEL}": _per_million(8.00, 40.00),
    "openai:gpt-6.2-sol": _per_million(2.00, 10.00),
    "openai:gpt-6.1-sol": _per_million(2.00, 10.00),
    "openai:gpt-6.1-terra": _per_million(1.00, 5.00),
    "openai:gpt-6-luna": _per_million(0.10, 0.50),
    "openai:gpt-5.6-sol": _per_million(5.00, 30.00),
    "openai:gpt-5.6-terra": _per_million(2.00, 12.00),
    "openai:gpt-5.6-luna": _per_million(0.20, 1.20),
    "openai:gpt-5.4": _per_million(2.50, 15.00),
    "openai:gpt-5": _per_million(1.25, 10.00),
    "openai:gpt-5-mini": _per_million(0.25, 2.00),
    # Gemini Developer API Standard text rates: https://aistudio.google.com/docs/pricing
    # Flash 3.6 and 3.8 are $0.75/$3.75 through December 31, 2026, then $1.50/$7.50.
    # Google routes 3.5 Flash to 3.6 Flash and 2.5 Pro to 3.8 Flash.
    "gemini:gemini-3.8-flash": _per_million(0.75, 3.75),
    "gemini:gemini-3.6-flash": _per_million(0.75, 3.75),
    "gemini:gemini-3.5-flash": _per_million(0.75, 3.75),
    # Pro Preview base rates apply to prompts up to 200k tokens.
    "gemini:gemini-3.1-pro-preview": _per_million(2.00, 12.00),
    "gemini:gemini-2.5-pro": _per_million(0.75, 3.75),
    # DeepSeek peak, cache-miss estimates for the static budget: https://api-docs.deepseek.com/quick_start/pricing/
    # The legacy deepseek-v4-flash ID is billed at deepseek-flash rates.
    "deepseek:deepseek-v4-pro": _per_million(1.32, 3.96),
    "deepseek:deepseek-flash": _per_million(0.30, 1.20),
    "deepseek:deepseek-v4-flash": _per_million(0.30, 1.20),
    # Amazon Bedrock Kimi K2.5, US East (N. Virginia): https://aws.amazon.com/bedrock/pricing/
    "bedrock:moonshotai.kimi-k2.5": _per_million(0.60, 3.00),
    # Bedrock's mantle gateway: the same model and region as the row above, reached through a different API surface.
    "bedrock_mantle:moonshotai.kimi-k2.5": _per_million(0.60, 3.00),
    # GPT-5.6 Luna, Bedrock commercial in-region Standard, up to 272k input tokens.
    # https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-openai-gpt-56-luna.html
    "bedrock_mantle:openai.gpt-5.6-luna": _per_million(0.22, 1.32),
    # Claude Sonnet 5 on Bedrock, Standard in-region / geographic cross-region.
    # https://assets.claude.com/5633dc848caa431115468f31c7085d695bbfb9cc.pdf#page=6
    "bedrock:us.anthropic.claude-sonnet-5": _per_million(2.20, 11.00),
    "bedrock_mantle:anthropic.claude-sonnet-5": _per_million(2.20, 11.00),
}
"""Public input/output rates checked on 2026-12-15 for the benchmark cost estimate."""


@dataclass(frozen=True)
class Provider:
    """One backend: which wire it speaks, where it lives, and which variable holds its key."""

    name: str
    wire: Wire
    base_url: str
    key_env: str
    key_required: bool = True


PROVIDERS: dict[str, Provider] = {
    "anthropic": Provider("anthropic", "anthropic-messages", "https://api.anthropic.com", "ANTHROPIC_API_KEY"),
    "openai": Provider("openai", "openai-chat", "https://api.openai.com/v1", "OPENAI_API_KEY"),
    "gemini": Provider(
        "gemini",
        "openai-chat",
        "https://generativelanguage.googleapis.com/v1beta/openai",
        "GEMINI_API_KEY",
    ),
    "deepseek": Provider("deepseek", "openai-chat", "https://api.deepseek.com/v1", "DEEPSEEK_API_KEY"),
    # A model served on the group's own hardware.
    "self_hosted": Provider("self_hosted", "openai-chat", "", "SELF_HOSTED_API_KEY", key_required=False),
    "bedrock": Provider("bedrock", "bedrock-converse", "", "AWS_BEARER_TOKEN_BEDROCK"),
    # The same account, reached through Bedrock's OpenAI-compatible gateway instead of Converse — the route that actually carries tool calls for BEDROCK_DEFAULT_MODEL.
    "bedrock_mantle": Provider("bedrock_mantle", "openai-chat", "", "AWS_BEARER_TOKEN_BEDROCK"),
}


@dataclass(frozen=True)
class ProviderSettings:
    """The pinned backend for one episode: which model answers, and with what credential."""

    provider: Provider
    model: str
    api_key: str = field(repr=False, default="")
    """Kept out of the repr, so no traceback or log line can carry the credential."""
    base_url: str = ""
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS
    temperature: float | None = None
    """Sampling temperature, sent only when set."""
    reasoning_effort: str | None = None

    @property
    def qualified_model(self) -> str:
        """How the bundle names the model."""
        return f"{self.provider.name}:{self.model}"

    @property
    def accepts_temperature(self) -> bool:
        """False when a caller must omit its temperature pin because the model refuses the parameter — Bedrock's Claude family, bare or US-profile id (see the PRICING comment above)."""
        return self.provider.wire != "openai-responses" and not (
            self.provider.name in ("bedrock", "bedrock_mantle") and "anthropic.claude" in self.model
        )

    @property
    def carries_tools(self) -> bool:
        """Whether this backend can be handed a tool definition at all."""
        return self.provider.wire != "bedrock-converse"

    @property
    def pricing(self) -> Pricing | None:
        return PRICING.get(self.qualified_model)

    def cost(self, tokens_in: int, tokens_out: int, cached_tokens: int = 0) -> float | None:
        pricing = self.pricing
        if pricing is None:
            return None
        if self.qualified_model == f"openai:{ASTRA_MODEL}":
            cached = min(max(cached_tokens, 0), tokens_in)
            if tokens_in > 272_000:
                return ((tokens_in - cached) * 16 + cached * 0.80 + tokens_out * 60) / 1e6
            return (
                (tokens_in - cached) * pricing.input_tokens + cached * 0.40 / 1e6 + tokens_out * pricing.output_tokens
            )
        return tokens_in * pricing.input_tokens + tokens_out * pricing.output_tokens

    @property
    def url(self) -> str:
        base = (self.base_url or self.provider.base_url).rstrip("/")
        if self.provider.wire == "anthropic-messages":
            return f"{base}/v1/messages"
        if self.provider.wire == "bedrock-converse":
            return f"{base}/model/{self.model}/converse"
        if self.provider.wire == "openai-responses":
            return f"{base}/responses"
        return f"{base}/chat/completions"


def settings_from_env(env: dict[str, str], provider: str, model: str | None = None) -> ProviderSettings | None:
    """Resolve the pinned backend, or None when its credential is absent."""
    if provider not in PROVIDERS:
        raise UntranslatableCall(f"unknown provider {provider!r}; known: {', '.join(sorted(PROVIDERS))}")
    spec = PROVIDERS[provider]
    api_key = env.get(spec.key_env, "")
    if spec.key_required and not api_key:
        return None

    base_url = env.get(f"MARATHON_{provider.upper()}_URL", "")
    if provider in ("bedrock", "bedrock_mantle"):
        # Both rows are the same Bedrock account, so they share a region and a model default; only the gateway (and therefore the wire) differs.
        region = env.get("MARATHON_BEDROCK_REGION", BEDROCK_DEFAULT_REGION)
        model = model or env.get("MARATHON_BEDROCK_MODEL_ID", BEDROCK_DEFAULT_MODEL)
        if provider == "bedrock":
            base_url = (
                base_url or env.get("MARATHON_BEDROCK_URL", "") or f"https://bedrock-runtime.{region}.amazonaws.com"
            )
        else:
            base_url = base_url or f"https://bedrock-mantle.{region}.api.aws/v1"
        base_url = base_url.replace("{region}", region)
    if provider == "self_hosted":
        base_url = base_url or env.get("SELF_HOSTED_BASE_URL", "")
        if not base_url:
            return None
    if not model:
        raise UntranslatableCall(f"provider {provider!r} names no model; the episode config must pin one")

    if provider == "openai":
        return _openai_settings(env, spec, model, api_key, base_url)
    return ProviderSettings(provider=spec, model=model, api_key=api_key, base_url=base_url)


def _openai_settings(env: dict[str, str], spec: Provider, model: str, api_key: str, base_url: str) -> ProviderSettings:
    mode = env.get("MARATHON_OPENAI_API_MODE", "auto")
    wires: dict[str, Wire] = {"responses": "openai-responses", "chat_completions": "openai-chat"}
    if mode == "auto":
        mode = "responses" if model.startswith(("gpt-6-", "gpt-6.")) else "chat_completions"
    if mode not in wires:
        raise UntranslatableCall("MARATHON_OPENAI_API_MODE must be auto, responses or chat_completions")

    effort = env.get("MARATHON_REASONING_EFFORT") or ("medium" if model == ASTRA_MODEL else None)
    allowed = ASTRA_EFFORTS if model == ASTRA_MODEL else OPENAI_EFFORTS
    if effort is not None and effort not in allowed:
        raise UntranslatableCall(f"MARATHON_REASONING_EFFORT must be one of {', '.join(sorted(allowed))}")
    try:
        output_limit = int(env.get("MARATHON_MAX_OUTPUT_TOKENS", str(DEFAULT_MAX_OUTPUT_TOKENS)))
    except ValueError as exc:
        raise UntranslatableCall("MARATHON_MAX_OUTPUT_TOKENS must be a positive integer") from exc
    if output_limit < 1 or (model == ASTRA_MODEL and output_limit > 128_000):
        raise UntranslatableCall("MARATHON_MAX_OUTPUT_TOKENS must be positive and at most 128000 for GPT-6.3 Astra")
    return ProviderSettings(
        provider=replace(spec, wire=wires[mode]),
        model=model,
        api_key=api_key,
        base_url=base_url,
        reasoning_effort=effort,
        max_output_tokens=output_limit,
    )


@dataclass(frozen=True)
class Text:
    """Words for the model to read."""

    text: str


@dataclass(frozen=True)
class ToolUse:
    """The model asking for a tool to be run."""

    id: str
    name: str
    arguments: dict


@dataclass(frozen=True)
class ToolResult:
    """What the tool plane answered, on its way back to the model."""

    tool_use_id: str
    text: str


Block = Text | ToolUse | ToolResult


@dataclass(frozen=True)
class ToolDefinition:
    """One tool the model may ask for, as the model is told about it."""

    name: str
    description: str
    schema: dict


@dataclass(frozen=True)
class Message:
    """One turn."""

    role: Literal["user", "assistant"]
    blocks: tuple[Block, ...]

    @property
    def texts(self) -> tuple[str, ...]:
        return tuple(block.text for block in self.blocks if isinstance(block, Text))


@dataclass(frozen=True)
class ModelCall:
    """A call in the one shape the proxy understands, whichever surface it arrived on."""

    messages: tuple[Message, ...]
    system: tuple[str, ...] = ()
    tools: tuple[ToolDefinition, ...] = ()
    reasoning_before_call: dict[str, tuple[dict, ...]] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class ModelAnswer:
    """What came back, in the one shape the proxy meters and answers from."""

    text: str
    tokens_in: int
    tokens_out: int
    stop_reason: str | None = None
    error: str | None = None
    """Why no answer came back, when none did."""
    tool_uses: tuple[ToolUse, ...] = ()
    cached_tokens: int = 0
    reasoning_tokens: int = 0
    reasoning_before_call: dict[str, tuple[dict, ...]] = field(default_factory=dict, repr=False)
    incomplete_reason: str | None = None


def request_for(settings: ProviderSettings, call: ModelCall) -> tuple[dict, dict]:
    """The body and headers for one provider call."""
    if settings.provider.wire == "anthropic-messages":
        return _anthropic_body(settings, call), {
            "Content-Type": "application/json",
            "x-api-key": settings.api_key,
            "anthropic-version": ANTHROPIC_VERSION,
        }
    if settings.provider.wire == "bedrock-converse":
        return _converse_body(settings, call), {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {settings.api_key}",
        }
    headers = {"Content-Type": "application/json"}
    if settings.api_key:
        headers["Authorization"] = f"Bearer {settings.api_key}"
    if settings.provider.wire == "openai-responses":
        return _responses_body(settings, call), headers
    return _openai_body(settings, call), headers


def answer_from(wire: Wire, payload: dict) -> ModelAnswer:
    """Translate one provider's answer into the shape the agent is given."""
    if wire == "anthropic-messages":
        return _anthropic_answer(payload)
    if wire == "bedrock-converse":
        return _converse_answer(payload)
    if wire == "openai-responses":
        return _responses_answer(payload)
    return _openai_answer(payload)


def _anthropic_block(block: Block) -> dict:
    if isinstance(block, Text):
        return {"type": "text", "text": block.text}
    if isinstance(block, ToolUse):
        return {"type": "tool_use", "id": block.id, "name": block.name, "input": block.arguments}
    return {"type": "tool_result", "tool_use_id": block.tool_use_id, "content": block.text}


def _anthropic_body(settings: ProviderSettings, call: ModelCall) -> dict:
    body: dict = {
        "model": settings.model,
        "max_tokens": settings.max_output_tokens,
        "messages": [
            {"role": message.role, "content": [_anthropic_block(block) for block in message.blocks]}
            for message in call.messages
        ],
    }
    if settings.temperature is not None:
        body["temperature"] = settings.temperature
    if call.system:
        body["system"] = [{"type": "text", "text": text} for text in call.system]
    if call.tools:
        body["tools"] = [
            {"name": tool.name, "description": tool.description, "input_schema": tool.schema} for tool in call.tools
        ]
    return body


def _anthropic_answer(payload: dict) -> ModelAnswer:
    blocks = payload.get("content") or []
    usage = payload.get("usage") or {}
    return ModelAnswer(
        text="".join(block["text"] for block in blocks if block.get("type") == "text" and "text" in block),
        tokens_in=int(usage.get("input_tokens", 0)),
        tokens_out=int(usage.get("output_tokens", 0)),
        stop_reason=payload.get("stop_reason"),
        tool_uses=tuple(
            ToolUse(id=block.get("id", ""), name=block.get("name", ""), arguments=block.get("input") or {})
            for block in blocks
            if block.get("type") == "tool_use"
        ),
    )


def _openai_messages(call: ModelCall) -> list[dict]:
    """One canonical turn can be several OpenAI ones: a tool result is its own message there."""
    messages: list[dict] = [{"role": "system", "content": text} for text in call.system]
    for message in call.messages:
        messages += [
            {"role": "tool", "tool_call_id": block.tool_use_id, "content": block.text}
            for block in message.blocks
            if isinstance(block, ToolResult)
        ]
        tool_calls = [
            {
                "id": block.id,
                "type": "function",
                "function": {"name": block.name, "arguments": json.dumps(block.arguments)},
            }
            for block in message.blocks
            if isinstance(block, ToolUse)
        ]
        text = "\n".join(message.texts)
        if text or tool_calls:
            turn: dict = {"role": message.role, "content": text or None}
            if tool_calls:
                turn["tool_calls"] = tool_calls
            messages.append(turn)
    return messages


def _responses_body(settings: ProviderSettings, call: ModelCall) -> dict:
    items = []
    for message in call.messages:
        for block in message.blocks:
            if isinstance(block, Text):
                kind = "output_text" if message.role == "assistant" else "input_text"
                items.append({"role": message.role, "content": [{"type": kind, "text": block.text}]})
            elif isinstance(block, ToolUse):
                items.extend(call.reasoning_before_call.get(block.id, ()))
                items.append(
                    {
                        "type": "function_call",
                        "call_id": block.id,
                        "name": block.name,
                        "arguments": json.dumps(block.arguments),
                    }
                )
            else:
                items.append({"type": "function_call_output", "call_id": block.tool_use_id, "output": block.text})
    body: dict = {
        "model": settings.model,
        "input": items,
        "max_output_tokens": settings.max_output_tokens,
        "store": False,
        "include": ["reasoning.encrypted_content"],
    }
    if settings.reasoning_effort is not None:
        body["reasoning"] = {"effort": settings.reasoning_effort}
    if call.system:
        body["instructions"] = "\n\n".join(call.system)
    if call.tools:
        body["tools"] = [
            {
                "type": "function",
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.schema,
                "strict": False,
            }
            for tool in call.tools
        ]
    return body


def _responses_answer(payload: dict) -> ModelAnswer:
    usage = payload.get("usage") or {}
    status = payload.get("status")
    text: list[str] = []
    uses: list[ToolUse] = []
    reasoning: list[dict] = []
    replay: dict[str, tuple[dict, ...]] = {}
    error = None
    incomplete_reason = None
    for item in payload.get("output") or []:
        if item.get("type") == "message":
            text.extend(part["text"] for part in item.get("content", []) if part.get("type") == "output_text")
        elif item.get("type") == "reasoning" and item.get("encrypted_content"):
            reasoning.append(item)
        elif item.get("type") == "function_call" and status == "completed":
            try:
                arguments = json.loads(item["arguments"])
                call_id, name = item["call_id"], item["name"]
                if not isinstance(arguments, dict) or not call_id or not name:
                    raise ValueError("missing call identity or non-object arguments")
            except (KeyError, ValueError, TypeError):
                error = "OpenAI Responses returned an invalid function call"
                break
            uses.append(ToolUse(call_id, name, arguments))
            if reasoning:
                replay[call_id] = tuple(reasoning)
                reasoning.clear()

    if status == "incomplete":
        incomplete_reason = (payload.get("incomplete_details") or {}).get("reason", "unknown")
        error = f"OpenAI Responses was incomplete: {incomplete_reason}"
    elif status != "completed":
        error = (payload.get("error") or {}).get("message") or f"OpenAI Responses returned status {status!r}"
    return ModelAnswer(
        text="\n".join(text),
        tokens_in=int(usage.get("input_tokens", 0)),
        tokens_out=int(usage.get("output_tokens", 0)),
        stop_reason="length" if status == "incomplete" else "tool_calls" if uses and not error else "stop",
        error=error,
        tool_uses=tuple(uses) if not error else (),
        cached_tokens=int((usage.get("input_tokens_details") or {}).get("cached_tokens", 0)),
        reasoning_tokens=int((usage.get("output_tokens_details") or {}).get("reasoning_tokens", 0)),
        reasoning_before_call=replay if not error else {},
        incomplete_reason=incomplete_reason,
    )


def _openai_body(settings: ProviderSettings, call: ModelCall) -> dict:
    # OpenAI's own endpoint refuses `max_tokens` from the gpt-5 generation on and wants
    # `max_completion_tokens`, and so does Bedrock's mantle gateway for the OpenAI models it serves
    # (`openai.gpt-5.6-luna` answers "'max_tokens' is not supported with this model"); the other
    # openai-chat backends still speak the older name.
    openai_model = settings.provider.name == "openai" or settings.model.startswith("openai.")
    cap = "max_completion_tokens" if openai_model else "max_tokens"
    body: dict = {
        "model": settings.model,
        cap: settings.max_output_tokens,
        "messages": _openai_messages(call),
    }
    if settings.temperature is not None:
        body["temperature"] = settings.temperature
    if settings.provider.name == "bedrock_mantle" and openai_model:
        # The gateway's chat-completions surface refuses function tools from the GPT-5.6 family unless reasoning is off: "Function tools with reasoning_effort are not supported for gpt-5.6-luna in /v1/chat/completions.
        body["reasoning_effort"] = "none"
    if settings.provider.name == "openai" and settings.reasoning_effort is not None:
        body["reasoning_effort"] = settings.reasoning_effort
    if call.tools:
        body["tools"] = [
            {
                "type": "function",
                "function": {"name": tool.name, "description": tool.description, "parameters": tool.schema},
            }
            for tool in call.tools
        ]
    return body


def _openai_answer(payload: dict) -> ModelAnswer:
    choices = payload.get("choices") or [{}]
    message = choices[0].get("message") or {}
    usage = payload.get("usage") or {}
    return ModelAnswer(
        text=message.get("content") or "",
        tokens_in=int(usage.get("prompt_tokens", 0)),
        tokens_out=int(usage.get("completion_tokens", 0)),
        stop_reason=choices[0].get("finish_reason"),
        tool_uses=tuple(_openai_tool_use(call) for call in message.get("tool_calls") or []),
    )


def _openai_tool_use(tool_call: dict) -> ToolUse:
    """One tool call."""
    function = tool_call.get("function") or {}
    raw = function.get("arguments")
    if isinstance(raw, dict):
        arguments = raw
    else:
        try:
            arguments = json.loads(raw or "{}")
        except json.JSONDecodeError:
            arguments = {}
    return ToolUse(
        id=tool_call.get("id", ""),
        name=function.get("name", ""),
        arguments=arguments if isinstance(arguments, dict) else {},
    )


def _converse_body(settings: ProviderSettings, call: ModelCall) -> dict:
    """Converse is kept text-only: tool calls go through bedrock_mantle instead."""
    if call.tools or any(not isinstance(block, Text) for message in call.messages for block in message.blocks):
        raise UntranslatableCall("the bedrock provider carries text only; pin another provider to use tools")
    # Converse carries the pinned temperature in inferenceConfig; without this a judge run that pins temperature 0 through this wire would record 0.0 while the model actually sampled at its default (the openai-chat and anthropic-messages bodies already emit it).
    inference: dict[str, object] = {"maxTokens": settings.max_output_tokens}
    if settings.temperature is not None:
        inference["temperature"] = settings.temperature
    return {
        "messages": [
            {"role": message.role, "content": [{"text": text} for text in message.texts]} for message in call.messages
        ],
        "inferenceConfig": inference,
        **({"system": [{"text": text} for text in call.system]} if call.system else {}),
    }


def _converse_answer(payload: dict) -> ModelAnswer:
    blocks = (payload.get("output") or {}).get("message", {}).get("content") or []
    usage = payload.get("usage") or {}
    return ModelAnswer(
        text="".join(block["text"] for block in blocks if "text" in block),
        tokens_in=int(usage.get("inputTokens", 0)),
        tokens_out=int(usage.get("outputTokens", 0)),
        stop_reason=payload.get("stopReason"),
    )
