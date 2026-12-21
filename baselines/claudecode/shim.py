"""The loopback endpoint Claude Code is pointed at: one whole call to the proxy per request."""

import json
import logging
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from baselines.claudecode import wire
from baselines.claudecode.errors import UnsupportedRequest

logger = logging.getLogger("marathon.baselines.claudecode.shim")

MESSAGES_PATH = "/v1/messages"
MODELS_PATH = "/v1/models"
UPSTREAM_TIMEOUT_S = 200.0


@dataclass
class Meter:
    """What one turn has spent, and whether it may spend more."""

    token_cap: int
    call_cap: int
    deadline: float
    """Monotonic time after which no further call is forwarded."""
    tokens_in: int = 0
    tokens_out: int = 0
    calls: int = 0
    cap_hit: str | None = None
    remaining_dollars: float | None = None
    dropped: Counter = field(default_factory=Counter)
    unexpected: Counter = field(default_factory=Counter)
    log: list[dict] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def admit(self) -> str | None:
        """Why the next call may not go, or None."""
        with self._lock:
            if self.cap_hit is None:
                if self.tokens_in + self.tokens_out >= self.token_cap:
                    self.cap_hit = "tokens"
                elif self.calls >= self.call_cap:
                    self.cap_hit = "iterations"
                elif time.monotonic() >= self.deadline:
                    self.cap_hit = "deadline"
            return self.cap_hit

    def count(self, payload: dict, dropped: Counter, elapsed_s: float, status: int) -> int:
        """One answered call."""
        usage = payload.get("usage") or {}
        with self._lock:
            self.calls += 1
            self.tokens_in += int(usage.get("input_tokens", 0))
            self.tokens_out += int(usage.get("output_tokens", 0))
            remaining = (payload.get("marathon_usage") or {}).get("remaining_dollars")
            if remaining is not None:
                self.remaining_dollars = float(remaining)
            # The answer that crosses the cap is delivered; the record says the turn crossed it whether or not another call follows, and `admit` refuses the next one.
            if self.cap_hit is None and self.tokens_in + self.tokens_out >= self.token_cap:
                self.cap_hit = "tokens"
            self.dropped.update(dropped)
            self.log.append(
                {
                    "call": self.calls,
                    "status": status,
                    "tokens_in": int(usage.get("input_tokens", 0)),
                    "tokens_out": int(usage.get("output_tokens", 0)),
                    "stop_reason": payload.get("stop_reason"),
                    "elapsed_s": round(elapsed_s, 3),
                    "error": payload.get("error"),
                }
            )
            return self.calls

    def stop(self, reason: str) -> None:
        with self._lock:
            self.cap_hit = self.cap_hit or reason


def forward(proxy_url: str, body: dict, phase: str) -> tuple[int, dict]:
    """One whole call to the proxy."""
    request = urllib.request.Request(
        f"{proxy_url}{MESSAGES_PATH}",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "X-Marathon-Phase": phase},
    )
    try:
        with urllib.request.urlopen(request, timeout=UPSTREAM_TIMEOUT_S) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read() or b"{}")
        except ValueError:
            payload = {}
        return exc.code, payload if isinstance(payload, dict) else {"error": str(payload)}
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        return 502, {"error": f"the proxy did not answer: {exc}"}


def serve(meter: Meter, proxy_url: str, phase: str, pinned_model: str, turn: int) -> tuple[ThreadingHTTPServer, str]:
    """Start the shim on loopback and return it with the base URL Claude Code is given."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 — the stdlib's naming
            if urlsplit(self.path).path != MESSAGES_PATH:
                self._unexpected()
                return
            started = time.monotonic()
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                scrubbed = wire.scrub(body if isinstance(body, dict) else {})
            except (ValueError, UnsupportedRequest) as exc:
                self._error(400, str(exc))
                return
            reason = meter.admit()
            if reason is not None:
                self._error(400, f"X5 turn cap reached ({reason}); this turn is over")
                return
            status, payload = forward(proxy_url, scrubbed.body, phase)
            ordinal = meter.count(payload, scrubbed.dropped, time.monotonic() - started, status)
            if status != 200:
                usage = payload.get("marathon_usage")
                self._error(
                    status,
                    f"{payload.get('error', 'the proxy refused the call')}"
                    + (f" | marathon_usage={json.dumps(usage)}" if usage else ""),
                )
                return
            message = wire.message_from(payload, scrubbed.model or pinned_model, f"msg_{phase}_{turn}_{ordinal}")
            if scrubbed.streamed:
                self._reply(200, wire.sse_body(message), "text/event-stream; charset=utf-8")
            else:
                self._reply(200, json.dumps(message).encode(), "application/json")

        def do_GET(self) -> None:  # noqa: N802 — the stdlib's naming
            if urlsplit(self.path).path != MODELS_PATH:
                self._unexpected()
                return
            listing = {
                "data": [
                    {
                        "id": pinned_model,
                        "type": "model",
                        "display_name": pinned_model,
                        "created_at": "1970-01-01T00:00:00Z",
                    }
                ],
                "has_more": False,
                "first_id": pinned_model,
                "last_id": pinned_model,
            }
            self._reply(200, json.dumps(listing).encode(), "application/json")

        def _unexpected(self) -> None:
            meter.unexpected[f"{self.command} {urlsplit(self.path).path}"] += 1
            self._error(404, f"no such path: {self.path}")

        def _error(self, status: int, message: str) -> None:
            self._reply(status, json.dumps(wire.error_body(status, message)).encode(), "application/json")

        def _reply(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            """The meter's log is the record of model traffic."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, name="x5-shim", daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"
