"""Query Loki logs for the agent tool plane."""

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request

from harness.errors import LokiError, http_detail, query_error_detail, read_with_retry

logger = logging.getLogger("marathon.harness.loki")


class Loki:
    """Read-only access to one Loki, by base URL."""

    def __init__(self, base_url: str, *, timeout_s: float = 15.0) -> None:
        self._base = base_url.rstrip("/")
        self._timeout = timeout_s

    def labels(self) -> list[str]:
        """The label names Loki knows."""
        return self._get("/loki/api/v1/labels")

    def search(self, expression: str, lookback_minutes: int, limit: int) -> list[dict]:
        """One LogQL range query over the trailing window, as Loki's raw stream list."""
        end_ns = time.time_ns()
        start_ns = end_ns - lookback_minutes * 60 * 1_000_000_000
        return self._get(
            "/loki/api/v1/query_range",
            {"query": expression, "start": str(start_ns), "end": str(end_ns), "limit": str(limit)},
        )["result"]

    def _get(self, path: str, params: dict[str, str] | None = None) -> dict | list:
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
            detail = query_error_detail(http_detail(exc), language="LogQL", expression=(params or {}).get("query"))
            raise LokiError(f"{url}: {detail}") from exc
        except json.JSONDecodeError as exc:
            raise LokiError(f"{url}: answer was not JSON: {exc}") from exc
        if payload.get("status") != "success":
            detail = query_error_detail(
                json.dumps(payload, ensure_ascii=False), language="LogQL", expression=(params or {}).get("query")
            )
            raise LokiError(f"{url}: {detail}")
        return payload["data"]
