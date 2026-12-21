"""Define harness errors and their recorded failure details."""

import json
import logging
import os
import time
import urllib.error
from collections.abc import Callable

logger = logging.getLogger("marathon.harness.errors")


class HarnessError(Exception):
    """Base for everything this package raises."""


class RecorderError(HarnessError):
    """A bundle write failed, or was attempted after the bundle was sealed."""


class PromError(HarnessError):
    """Prometheus was unreachable, or answered with something this client cannot read."""


class LokiError(HarnessError):
    """Loki was unreachable, or answered with something this client cannot read."""


class JaegerError(HarnessError):
    """Jaeger was unreachable, or answered with something this client cannot read."""


class EpisodeError(HarnessError):
    """The episode cannot start or cannot continue: failed preflight, or a failed injection."""


class CoverageError(HarnessError):
    """Certification measured a schedule that violates the alert-coverage invariant: a problem fired nothing and was not declared ``alert_silent``, or two undeclared problems certified to the same signature shape."""


class UnadmittedProblemError(HarnessError):
    """A schedule names a library row no sweep has admitted, so no release may be rendered for it."""


class FrozenReleaseError(HarnessError):
    """Certification was pointed at a release directory that already carries certification outputs."""


class UntranslatableCall(HarnessError):
    """The agent asked the metering proxy for something its translation does not cover."""


def http_detail(exc: Exception) -> str:
    """The reason a query backend rejected a request, not merely that it did."""
    body = ""
    if isinstance(exc, urllib.error.HTTPError):
        try:
            body = (exc.read() or b"").decode("utf-8", "replace").strip()
        except (OSError, ValueError):
            body = ""
    return f"{exc}: {body}" if body else str(exc)


def query_error_detail(detail: str, *, language: str, expression: str | None) -> str:
    """Expose the decoded query and preserve the backend's diagnosis without rewriting either."""
    if expression is None or not any(marker in detail.lower() for marker in ("parse error", "syntax error")):
        return detail
    return (
        f"{language} parse error. Query (JSON string; decode once): {json.dumps(expression, ensure_ascii=False)}\n"
        f"Backend: {detail}\n"
        "Correct the expression before calling again; the same invalid query was not automatically retried."
    )


TRANSIENT_ATTEMPTS = int(os.environ.get("MARATHON_READ_ATTEMPTS", "8"))
"""How many times a query backend is asked before its failure is called real."""

TRANSIENT_BACKOFF_S = float(os.environ.get("MARATHON_READ_BACKOFF_S", "3.0"))
"""Seconds between those attempts."""


def read_with_retry[T](fetch: Callable[[], T], *, url: str, attempts: int = TRANSIENT_ATTEMPTS) -> T:
    """Run one read of a query backend, retrying only what a retry can actually fix."""
    last: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return fetch()
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            last = exc
            if attempt < attempts:
                logger.warning("%s: %s (attempt %d of %d, retrying)", url, exc, attempt, attempts)
                time.sleep(TRANSIENT_BACKOFF_S)
    assert last is not None
    raise last
