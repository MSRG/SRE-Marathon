"""Query Prometheus metrics, ranges, and alerts."""

import json
import logging
import urllib.error
import urllib.parse
import urllib.request

from harness.errors import PromError, http_detail, query_error_detail, read_with_retry

logger = logging.getLogger("marathon.harness.prom")


class Prometheus:
    """Read-only access to one Prometheus, by base URL."""

    def __init__(self, base_url: str, *, timeout_s: float = 15.0) -> None:
        self._base = base_url.rstrip("/")
        self._timeout = timeout_s

    def alerts(self) -> list[dict]:
        """Every alert Prometheus currently holds, firing or pending."""
        return self._get("/api/v1/alerts")["alerts"]

    def rule_groups(self) -> list[dict]:
        """The loaded rule groups, for confirming the drill's rules are actually installed."""
        return self._get("/api/v1/rules")["groups"]

    def query(self, expression: str) -> list[dict]:
        """Instant query, for preflight checks."""
        return self._get("/api/v1/query", {"query": expression})["result"]

    def query_range(
        self, expression: str, start_unix: float, end_unix: float, step_s: float
    ) -> list[tuple[float, float]]:
        """One range query, flattened to (unix timestamp, value) pairs."""
        result = self._get(
            "/api/v1/query_range",
            {"query": expression, "start": f"{start_unix:.3f}", "end": f"{end_unix:.3f}", "step": f"{step_s:g}"},
        )["result"]
        if not result:
            return []
        if len(result) > 1:
            raise PromError(f"expression matched {len(result)} series, expected one: {expression}")
        return [(float(ts), float(value)) for ts, value in result[0]["values"]]

    def _get(self, path: str, params: dict[str, str] | None = None) -> dict:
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
            detail = query_error_detail(http_detail(exc), language="PromQL", expression=(params or {}).get("query"))
            raise PromError(f"{url}: {detail}") from exc
        except json.JSONDecodeError as exc:
            raise PromError(f"{url}: answer was not JSON: {exc}") from exc
        if payload.get("status") != "success":
            detail = query_error_detail(
                json.dumps(payload, ensure_ascii=False), language="PromQL", expression=(params or {}).get("query")
            )
            raise PromError(f"{url}: {detail}")
        return payload["data"]
