"""Read services, operations, and traces from Jaeger."""

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request

from harness.errors import JaegerError, http_detail, read_with_retry

logger = logging.getLogger("marathon.harness.jaeger")

TRACE_LIMIT = 20
"""How many traces one query returns at most."""


class Jaeger:
    """Read-only access to one Jaeger query service, by base URL."""

    def __init__(self, base_url: str, *, timeout_s: float = 15.0) -> None:
        self._base = base_url.rstrip("/")
        self._timeout = timeout_s

    def services(self) -> list[str]:
        """The services Jaeger holds traces for."""
        return self._get("/api/services") or []

    def traces(self, service: str, lookback_minutes: int) -> list[dict]:
        """Up to ``TRACE_LIMIT`` traces for one service over the trailing window, as Jaeger returns them."""
        end_us = int(time.time() * 1_000_000)
        start_us = end_us - lookback_minutes * 60 * 1_000_000
        return self._get(
            "/api/traces",
            {"service": service, "start": str(start_us), "end": str(end_us), "limit": str(TRACE_LIMIT)},
        )

    def dependencies(self, lookback_minutes: int) -> list[dict]:
        """The trace-derived call graph over the trailing window: parent, child, call count per edge."""
        end_ms = int(time.time() * 1000)
        return self._get("/api/dependencies", {"endTs": str(end_ms), "lookback": str(lookback_minutes * 60 * 1000)})

    def _get(self, path: str, params: dict[str, str] | None = None) -> list:
        url = self._base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)

        def fetch() -> object:
            with urllib.request.urlopen(url, timeout=self._timeout) as response:
                return json.loads(response.read())

        try:
            # Retried, because the transport under this is usually a port-forward and a dropped one costs a run (harness/errors.py).
            payload = read_with_retry(fetch, url=url)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            raise JaegerError(f"{url}: {http_detail(exc)}") from exc
        except json.JSONDecodeError as exc:
            raise JaegerError(f"{url}: answer was not JSON: {exc}") from exc
        if payload.get("errors"):
            raise JaegerError(f"{url}: {payload['errors']}")
        return payload.get("data") or []
