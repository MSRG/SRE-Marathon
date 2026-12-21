"""Learning curves: the per-problem rows, and their means by family-occurrence index.

A learning curve is the per-fault stage verdicts and stage times plotted against how many times the
agent has already met that problem family in the run. A flat curve says an agent's memory did not
help it the second time, whatever that memory contains, which is why the rows are keyed this way.
"""

from dataclasses import dataclass
from typing import Any

from analysis.inputs import RunDocument
from analysis.statistics import Estimate, estimate

CURVE_METRICS: tuple[tuple[str, str], ...] = (
    ("correlated", "lifecycle.correlated"),
    ("located", "lifecycle.located"),
    ("repaired", "lifecycle.repaired"),
    ("time_to_detect_s", "lifecycle.time_to_detect_s"),
    ("time_to_locate_s", "lifecycle.time_to_locate_s"),
    ("time_to_repair_s", "lifecycle.time_to_repair_s"),
)
"""What is plotted against occurrence index, and where it lives in a problem row."""


@dataclass(frozen=True)
class ProblemRow:
    """One problem occurrence in one run — the finest grain the aggregator publishes."""

    run_id: str
    agent_id: str
    condition: str
    seed: int
    problem_id: str
    family: str
    category: str
    occurrence_index: int
    path: str
    values: dict[str, float | None]


def problem_rows(runs: list[RunDocument]) -> list[ProblemRow]:
    """Every scored problem occurrence, in a stable order."""
    rows = [
        ProblemRow(
            run_id=run.run_id,
            agent_id=run.agent_id,
            condition=run.condition,
            seed=run.seed,
            problem_id=str(problem.get("problem_id", "")),
            family=str(problem.get("family", "")),
            category=str(problem.get("category", "")),
            occurrence_index=int(problem.get("occurrence_index", 0)),
            path=str(problem.get("path", "")),
            values={name: _read(problem, path) for name, path in CURVE_METRICS},
        )
        for run in runs
        for problem in run.problems
    ]
    return sorted(rows, key=lambda row: (row.agent_id, row.condition, row.family, row.occurrence_index, row.seed))


def learning_curves(rows: list[ProblemRow], cell_label: str) -> dict[str, dict[str, dict[str, Estimate]]]:
    """Per family and occurrence index, the mean and CI of each curve metric over seeds.

    The occurrence index is a string key because this becomes JSON, where object keys are strings
    and a reader should not have to know that ``"0"`` was once an integer.
    """
    curves: dict[str, dict[str, dict[str, Estimate]]] = {}
    for family in sorted({row.family for row in rows}):
        by_occurrence: dict[str, dict[str, Estimate]] = {}
        family_rows = [row for row in rows if row.family == family]
        for index in sorted({row.occurrence_index for row in family_rows}):
            at_index = sorted((row for row in family_rows if row.occurrence_index == index), key=lambda row: row.seed)
            metrics = {
                name: estimate(
                    [row.values[name] for row in at_index],
                    f"{cell_label}|curve|{family}|{index}|{name}",
                )
                for name, _ in CURVE_METRICS
            }
            by_occurrence[str(index)] = {name: value for name, value in metrics.items() if value.n or value.n_missing}
        curves[family] = by_occurrence
    return curves


def _read(problem: dict[str, Any], path: str) -> float | None:
    """A problem row's value, with booleans read as 1.0 and 0.0 — a verdict is a rate once averaged."""
    node: Any = problem
    for part in path.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    if isinstance(node, bool):
        return float(node)
    return float(node) if isinstance(node, (int, float)) else None
