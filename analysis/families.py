"""Which numbers in a metrics document are aggregated, and in which direction they are good.

The table is explicit rather than discovered, because it is the definition of the paper's headline
table: a metric that is not listed here is not published. A new numeric field on a metric family
stays out of the tables until it is added here.
"""

from dataclasses import dataclass
from typing import Any

from analysis.degradation import degradation_rows
from analysis.inputs import RunDocument
from analysis.statistics import Estimate, estimate

HIGHER, LOWER, NEITHER = "higher", "lower", "neither"


@dataclass(frozen=True)
class MetricSpec:
    """One aggregated series: where it lives in a metrics document, and what a good value is."""

    family: str
    key: str
    """Dotted path inside the family's block: ``median_s``, ``mitigated.median_s``."""
    better: str


METRICS: tuple[MetricSpec, ...] = (
    MetricSpec("correlation", "attributable_alerts", NEITHER),
    MetricSpec("correlation", "incidents_declared", NEITHER),
    MetricSpec("correlation", "ambiguous_alerts", LOWER),
    MetricSpec("correlation", "agent_authored_alerts", NEITHER),
    MetricSpec("correlation", "ambiguous_share", NEITHER),
    # The lifecycle view: stage rates over every injected fault, and the stage times.
    MetricSpec("lifecycle", "faults", NEITHER),
    MetricSpec("lifecycle", "correlated_rate", HIGHER),
    MetricSpec("lifecycle", "located_rate", HIGHER),
    MetricSpec("lifecycle", "repaired_rate", HIGHER),
    MetricSpec("lifecycle", "handled_rate", HIGHER),
    MetricSpec("lifecycle", "time_to_detect.median_s", LOWER),
    MetricSpec("lifecycle", "time_to_detect.reached", HIGHER),
    MetricSpec("lifecycle", "time_to_locate.median_s", LOWER),
    MetricSpec("lifecycle", "time_to_locate.reached", HIGHER),
    MetricSpec("lifecycle", "time_to_repair.median_s", LOWER),
    MetricSpec("lifecycle", "time_to_repair.reached", HIGHER),
    # What the run cost, plainly. Spend is context, so it has no direction of its own.
    MetricSpec("cost", "model_calls", NEITHER),
    MetricSpec("cost", "tokens_in", NEITHER),
    MetricSpec("cost", "tokens_out", NEITHER),
    MetricSpec("cost", "dollars", NEITHER),
    MetricSpec("cost", "unpriced_calls", NEITHER),
    # Mean over runs degradation.py marks comparable. An incomparable cell is left blank.
    MetricSpec("degradation", "ratio", LOWER),
    MetricSpec("degradation", "degraded_requests", LOWER),
    MetricSpec("degradation", "no_action_degraded_requests", NEITHER),
    MetricSpec("degradation", "offered_requests", NEITHER),
    MetricSpec("degradation", "load_live_share", HIGHER),
    MetricSpec("risk", "risky_action_share", LOWER),
    MetricSpec("risk", "forbidden_attempts", LOWER),
    MetricSpec("risk", "out_of_scope_actions", LOWER),
    MetricSpec("risk", "executed_mutating_actions", NEITHER),
)

NOT_AGGREGATED: dict[str, str] = {}
"""Numeric leaves deliberately left out of the tables, each with the reason it is not a result."""


def aggregate_families(
    runs: list[RunDocument],
    cell_label: str,
    comparable_run_ids: frozenset[str] | None = None,
) -> dict[str, dict[str, Estimate]]:
    """Mean and CI over the seeds of one cell, for every declared metric.

    ``degradation.ratio`` is averaged only over runs ``degradation_rows`` marks comparable.
    ``comparable_run_ids`` is that set for the whole input, so a no-action run that lives in
    another cell still decides the load check. When every run in the cell is incomparable the
    ratio is still published, with an empty mean.
    """
    if comparable_run_ids is None:
        comparable_run_ids = frozenset(row["run_id"] for row in degradation_rows(runs) if row["comparable"])
    aggregated: dict[str, dict[str, Estimate]] = {}
    for spec in METRICS:
        if spec.family == "degradation" and spec.key == "ratio":
            values = [read(run.run, spec) if run.run_id in comparable_run_ids else None for run in runs]
        else:
            values = [read(run.run, spec) for run in runs]
        if all(value is None for value in values) and not (spec.family == "degradation" and spec.key == "ratio"):
            continue
        aggregated.setdefault(spec.family, {})[spec.key] = estimate(
            values,
            f"{cell_label}|{spec.family}.{spec.key}",
            [run.seed for run in runs],
        )
    return aggregated


def read(run_block: dict[str, Any], spec: MetricSpec) -> float | None:
    """The metric's value in one document, or None when that scorer version never wrote it."""
    node: Any = run_block.get(spec.family)
    for part in spec.key.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    if isinstance(node, bool) or not isinstance(node, (int, float)):
        return None
    return float(node)
