"""The adapter's place on the model wire: every Codex model call passes here on its way to the proxy."""

import json
import logging
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from baselines.common.xtrack import TURN_ITERATION_CAP, TURN_TOKEN_CAP

logger = logging.getLogger("marathon.baselines.codex.meter")

RESPONSES_PATH = "/v1/responses"
UPSTREAM_TIMEOUT_S = 600.0


@dataclass
class Meter:
    """What this turn has spent, as the proxy reported it, and which cap ended it if one did."""

    tokens_in: int = 0
    tokens_out: int = 0
    calls: int = 0
    cap_hit: str | None = None
    log: list[dict] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def admit(self) -> str | None:
        """Why the next call may not go, or None."""
        with self._lock:
            if self.cap_hit is None and self.calls >= TURN_ITERATION_CAP:
                self.cap_hit = "iterations"
            elif self.cap_hit is None and self.tokens_in + self.tokens_out >= TURN_TOKEN_CAP:
                self.cap_hit = "tokens"
            if self.cap_hit is None:
                return None
            return f"this turn's {self.cap_hit} cap is spent: end the turn now with your handoff block"

    def count(self, status: int, usage: dict | None, error: str | None) -> None:
        with self._lock:
            self.calls += 1
            if usage:
                self.tokens_in += int(usage.get("input_tokens", 0) or 0)
                self.tokens_out += int(usage.get("output_tokens", 0) or 0)
            self.log.append({"status": status, "usage": usage, "error": error})

    def stop(self, reason: str) -> None:
        with self._lock:
            self.cap_hit = self.cap_hit or reason


def serve(proxy_url: str, meter: Meter) -> tuple[ThreadingHTTPServer, str]:
    """The forwarder on loopback."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 — the stdlib's naming
            if self.path != RESPONSES_PATH:
                self._send(
                    404, "application/json", json.dumps({"error": {"message": f"no such path: {self.path}"}}).encode()
                )
                return
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            refusal = meter.admit()
            if refusal is not None:
                self._send(
                    400,
                    "application/json",
                    json.dumps({"error": {"type": "marathon_cap", "message": refusal}}).encode(),
                )
                return
            status, content_type, answer = _forward(
                proxy_url + RESPONSES_PATH, body, self.headers.get("Content-Type", "application/json")
            )
            meter.count(status, *_usage(answer, content_type))
            self._send(status, content_type, answer)

        def _send(self, status: int, content_type: str, encoded: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, *args) -> None:
            """The meter's log is the record."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def _forward(url: str, body: bytes, content_type: str) -> tuple[int, str, bytes]:
    """One call to the proxy, whole."""
    request = urllib.request.Request(url, data=body, headers={"Content-Type": content_type})
    try:
        with urllib.request.urlopen(request, timeout=UPSTREAM_TIMEOUT_S) as response:
            return response.status, response.headers.get("Content-Type", "application/json"), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Content-Type", "application/json"), exc.read()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.warning("the proxy did not answer: %s", exc)
        return 502, "application/json", json.dumps({"error": {"type": "marathon_proxy", "message": str(exc)}}).encode()


def _usage(answer: bytes, content_type: str) -> tuple[dict | None, str | None]:
    """The usage and error the proxy put in its answer, from the completed event or the plain object."""
    payload: dict = {}
    try:
        if content_type.startswith("text/event-stream"):
            for line in answer.decode("utf-8", "replace").splitlines():
                if line.startswith("data: "):
                    event = json.loads(line[len("data: ") :])
                    if event.get("type") in {"response.completed", "response.incomplete", "response.failed"}:
                        payload = event.get("response") or {}
        else:
            payload = json.loads(answer or b"{}")
    except (json.JSONDecodeError, AttributeError):
        return None, "the proxy's answer was not readable"
    error = payload.get("error")
    return payload.get("usage"), (error.get("message") if isinstance(error, dict) else error)
