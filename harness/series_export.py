"""Export scored Prometheus time series into the run bundle."""

import logging
import math

from harness.clock import EpisodeClock
from harness.config import ScoredService
from harness.prom import Prometheus
from scoring.openmetrics import parse_series

logger = logging.getLogger("marathon.harness.series")

FILENAME = "scored.om"
METRICS = ("request_rate", "error_fraction", "slow_fraction")


def export(
    prometheus: Prometheus,
    clock: EpisodeClock,
    services: tuple[ScoredService, ...],
    *,
    end_s: float,
    step_s: float,
) -> dict[str, str]:
    """Query every scored series and render them as one OpenMetrics file."""
    start_unix, end_unix = clock.unix_at(0.0), clock.unix_at(end_s)
    samples: dict[str, list[tuple[str, float, float]]] = {name: [] for name in METRICS}

    for scored in services:
        for name in METRICS:
            expression = getattr(scored, name)
            points = prometheus.query_range(expression, start_unix, end_unix, step_s)
            for unix_ts, value in points:
                offset = unix_ts - clock.epoch_unix
                # Float noise can make the first sample land a fraction of a microsecond before the epoch, which renders as "-0.000".
                samples[name].append((scored.service, max(offset, 0.0), _finite(value, name, scored.service)))
            logger.info("exported %d samples of %s for %s", len(points), name, scored.service)

    return {FILENAME: _render(samples)}


def _finite(value: float, metric: str, service: str) -> float:
    """Prometheus reports NaN where an expression had nothing to divide."""
    if math.isfinite(value):
        return value
    logger.debug("%s for %s had a non-finite sample; recorded as zero", metric, service)
    return 0.0


def _render(samples: dict[str, list[tuple[str, float, float]]]) -> str:
    lines = []
    for name in METRICS:
        if not samples[name]:
            continue
        lines.append(f"# TYPE {name} gauge")
        for service, ts_s, value in sorted(samples[name]):
            lines.append(f'{name}{{service="{service}"}} {value:.6f} {ts_s:.3f}')
    lines.append("# EOF")
    text = "\n".join(lines) + "\n"

    parse_series(text, source="<series_export>")
    return text
