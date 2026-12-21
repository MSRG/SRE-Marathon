import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from http.client import RemoteDisconnected
from typing import Any

PROXY_PHASE_HEADER = "X-Marathon-Phase"


@dataclass(frozen=True)
class ModelCompletion:
    """One model response plus the usage data required by the budget ledger."""

    text: str
    input_tokens: int
    output_tokens: int
    total_tokens: int
    duration_ms: int
    request_id: str | None = None
    dollars: float | None = None
    remaining_dollars: float | None = None


class ProxyModelClient:
    """A model client that can reach only the harness's metering proxy."""

    def __init__(self, base_url: str, timeout: int, phase: str = "diagnose"):
        if not base_url.strip():
            raise ValueError("MARATHON_PROXY_URL must not be empty")
        if timeout <= 0:
            raise ValueError("timeout must be greater than zero")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.phase = phase
        self.last_completion_metadata: dict[str, Any] = {}

    def set_phase(self, phase: str) -> None:
        if not phase.strip():
            raise ValueError("phase must not be empty")
        self.phase = phase

    def complete(self, prompt: str, max_new_tokens: int) -> str:
        return self.complete_with_metadata(prompt, max_new_tokens).text

    def complete_with_metadata(self, prompt: str, max_new_tokens: int) -> ModelCompletion:
        if max_new_tokens <= 0:
            raise ValueError("max_new_tokens must be greater than zero")
        self.last_completion_metadata = {}
        started_at = time.monotonic()
        request = urllib.request.Request(
            self.base_url + "/v1/chat/completions",
            data=json.dumps({"messages": [{"role": "user", "content": prompt}]}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "application/json", PROXY_PHASE_HEADER: self.phase},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                body_text = response.read().decode("utf-8")
                response_headers = getattr(response, "headers", {}) or {}
                response_request_id = response_headers.get("x-request-id")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"metering proxy refused the model call with HTTP {exc.code}: {body}") from exc
        except (urllib.error.URLError, RemoteDisconnected, TimeoutError) as exc:
            raise RuntimeError(f"could not reach the metering proxy at {self.base_url}: {exc}") from exc

        try:
            data = json.loads(body_text)
        except json.JSONDecodeError as exc:
            raise RuntimeError("metering proxy returned non-JSON content") from exc
        if not isinstance(data, dict):
            raise RuntimeError("metering proxy returned JSON that was not an object")
        if data.get("error"):
            raise RuntimeError(f"metering proxy error: {data['error']}")
        input_tokens, output_tokens, total_tokens = _extract_usage(data)
        marathon_usage = data.get("marathon_usage") if isinstance(data.get("marathon_usage"), dict) else {}
        completion = ModelCompletion(
            text=_extract_openai_text(data),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            duration_ms=max(0, round((time.monotonic() - started_at) * 1000)),
            request_id=data.get("id") or response_request_id,
            dollars=_optional_float(marathon_usage.get("call_dollars")),
            remaining_dollars=_optional_float(marathon_usage.get("remaining_dollars")),
        )
        self.last_completion_metadata = {
            "input_tokens": completion.input_tokens,
            "output_tokens": completion.output_tokens,
            "total_tokens": completion.total_tokens,
            "duration_ms": completion.duration_ms,
            "request_id": completion.request_id,
            "phase": self.phase,
            "dollars": completion.dollars,
            "remaining_dollars": completion.remaining_dollars,
        }
        return completion


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise RuntimeError("metering proxy returned invalid dollar metadata")
    return float(value)


def _token_count(usage: dict[str, Any], responses_name: str, chat_name: str) -> int:
    value = usage.get(responses_name, usage.get(chat_name, 0))
    return int(value or 0)


def _extract_usage(data: dict[str, Any]) -> tuple[int, int, int]:
    usage = data.get("usage") or {}
    if not isinstance(usage, dict):
        return 0, 0, 0
    input_tokens = _token_count(usage, "input_tokens", "prompt_tokens")
    output_tokens = _token_count(usage, "output_tokens", "completion_tokens")
    total_tokens = int(usage.get("total_tokens") or input_tokens + output_tokens)
    return input_tokens, output_tokens, total_tokens


def _extract_openai_text(data):
    """The assistant's text from the proxy's chat-completions answer (`harness/proxy.py`)."""
    choices = data.get("choices", [])
    if choices:
        message = choices[0].get("message", {})
        content = message.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            for item in content:
                if isinstance(item, dict):
                    text = item.get("text")
                    if text:
                        return text

    return ""
