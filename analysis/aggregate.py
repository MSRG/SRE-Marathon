"""The stage itself: metrics documents in, one results document out.

Everything the paper prints is assembled here — cell means with their intervals, the learning
curves, the Marathon Score with its gate and stage rates, per-run degradation, and the ablation
deltas. There is no other path to a published number.
"""

from dataclasses import dataclass
from typing import Any

from analysis import AGGREGATOR_VERSION
from analysis.curves import ProblemRow, learning_curves, problem_rows
from analysis.degradation import degradation_rows
from analysis.errors import CellError
from analysis.families import aggregate_families
from analysis.inputs import InputSet, RunDocument, excluded_rows, portable_path
from analysis.marathon import CellScore, score_cell
from analysis.statistics import Estimate, delta


@dataclass(frozen=True)
class Cell:
    """One (agent, condition) cell and the seeds that ran in it."""

    agent_id: str
    condition: str
    runs: tuple[RunDocument, ...]
    rows: tuple[ProblemRow, ...]
    families: dict[str, dict[str, Estimate]]
    marathon: CellScore

    @property
    def label(self) -> str:
        return f"{self.agent_id}|{self.condition}"


def aggregate(inputs: InputSet) -> dict[str, Any]:
    """Build the results document from an admitted input set."""
    rows = degradation_rows(list(inputs.runs))
    comparable = frozenset(row["run_id"] for row in rows if row["comparable"])
    cells = _cells(inputs, comparable)
    return {
        "aggregator": {"version": AGGREGATOR_VERSION},
        "versions": inputs.versions,
        "inputs": _inputs_block(inputs),
        "cells": [_cell_json(cell) for cell in cells],
        "ablations": _ablations(cells, inputs.controls),
        "leaderboard": _leaderboard(cells),
        "degradation": rows,
    }


def _cells(inputs: InputSet, comparable_run_ids: frozenset[str]) -> list[Cell]:
    grouped: dict[tuple[str, str], list[RunDocument]] = {}
    for run in inputs.runs:
        grouped.setdefault(run.cell, []).append(run)

    cells = []
    for (agent_id, condition), runs in sorted(grouped.items()):
        ordered = sorted(runs, key=lambda run: run.seed)
        label = f"{agent_id}|{condition}"
        rows = tuple(problem_rows(ordered))
        cells.append(
            Cell(
                agent_id=agent_id,
                condition=condition,
                runs=tuple(ordered),
                rows=rows,
                families=aggregate_families(ordered, label, comparable_run_ids),
                marathon=score_cell(ordered, label),
            )
        )
    return cells


def _inputs_block(inputs: InputSet) -> dict[str, Any]:
    """Which runs were aggregated, which failed runs were excluded and why, and what each flags.

    A scorer flag is what a reader must know before quoting the number beside it — an unmeasured
    impact, an incomplete series, an inconclusive symptom. The stage averages the number
    anyway, because a flag is not an exclusion, but it carries the flag through so the mean and its
    caveat cannot be separated. Only raised flags appear; an empty list is not news.
    """
    return {
        "runs": [
            {
                "run_id": run.run_id,
                "agent_id": run.agent_id,
                "condition": run.condition,
                "seed": run.seed,
                "path": portable_path(run.path),
                "flags": {name: raised for name, raised in sorted(run.flags.items()) if raised},
            }
            for run in sorted(inputs.runs, key=lambda run: (run.agent_id, run.condition, run.seed))
        ],
        "excluded": excluded_rows(inputs.excluded),
        "n_aggregated": len(inputs.runs),
        "n_excluded": len(inputs.excluded),
    }


def _cell_json(cell: Cell) -> dict[str, Any]:
    return {
        "agent_id": cell.agent_id,
        "condition": cell.condition,
        "seeds": [run.seed for run in cell.runs],
        "run_ids": [run.run_id for run in cell.runs],
        "families": {
            family: {key: _estimate_json(value) for key, value in sorted(metrics.items())}
            for family, metrics in sorted(cell.families.items())
        },
        "marathon_score": {
            **_estimate_json(cell.marathon.score),
            "per_run": [
                {"run_id": score.run_id, "score": score.score, "gated": score.gated, "faults": score.faults}
                for score in cell.marathon.runs
            ],
        },
        "curves": {
            family: {
                index: {name: _estimate_json(value) for name, value in sorted(metrics.items())}
                for index, metrics in sorted(by_index.items(), key=lambda item: int(item[0]))
            }
            for family, by_index in sorted(learning_curves(list(cell.rows), cell.label).items())
        },
        "problems": [
            {
                "run_id": row.run_id,
                "seed": row.seed,
                "problem_id": row.problem_id,
                "family": row.family,
                "category": row.category,
                "occurrence_index": row.occurrence_index,
                "path": row.path,
                **row.values,
            }
            for row in cell.rows
        ],
    }


def _ablations(cells: list[Cell], controls: dict[str, str]) -> list[dict[str, Any]]:
    """Deltas against the matching control cell — same condition, the declared control agent.

    A cell whose control is not in the input set is reported as unpaired rather than skipped: an
    ablation grid with a silently missing row is a grid that overstates what was measured.
    """
    by_cell = {(cell.agent_id, cell.condition): cell for cell in cells}
    ablations = []
    for cell in cells:
        control_agent = controls.get(cell.agent_id)
        if control_agent is None:
            continue
        if control_agent == cell.agent_id:
            raise CellError(f"the run index makes {cell.agent_id} its own ablation control")
        control = by_cell.get((control_agent, cell.condition))
        if control is None:
            ablations.append(
                {
                    "agent_id": cell.agent_id,
                    "condition": cell.condition,
                    "control_agent_id": control_agent,
                    "unpaired": f"no run of control {control_agent} in condition {cell.condition}",
                }
            )
            continue
        ablations.append(
            {
                "agent_id": cell.agent_id,
                "condition": cell.condition,
                "control_agent_id": control_agent,
                "families": _family_deltas(cell, control),
                "marathon_score": _estimate_json(
                    delta(cell.marathon.score, control.marathon.score, f"{cell.label}|delta|marathon_score")
                ),
            }
        )
    return ablations


def _family_deltas(cell: Cell, control: Cell) -> dict[str, dict[str, Any]]:
    deltas: dict[str, dict[str, Any]] = {}
    for family, metrics in sorted(cell.families.items()):
        control_metrics = control.families.get(family, {})
        for key, value in sorted(metrics.items()):
            if key not in control_metrics:
                continue
            label = f"{cell.label}|delta|{family}.{key}"
            deltas.setdefault(family, {})[key] = _estimate_json(delta(value, control_metrics[key], label))
    return deltas


def _leaderboard(cells: list[Cell]) -> list[dict[str, Any]]:
    """One row per cell, ranked by the Marathon Score, with its intervals, stage rates and gate.

    A cell whose score is undefined — no fault injected, or documents that predate the stage
    verdicts — is listed after the ranked ones with no rank, rather than dropped.
    """
    ranked = sorted(
        (cell for cell in cells if cell.marathon.score.mean is not None),
        key=lambda cell: (-cell.marathon.score.mean, cell.label),
    )
    unranked = [cell for cell in cells if cell.marathon.score.mean is None]
    places = [(place, cell) for place, cell in enumerate(ranked, start=1)] + [(None, cell) for cell in unranked]
    return [
        {
            "rank": place,
            "agent_id": cell.agent_id,
            "condition": cell.condition,
            "seeds": len(cell.runs),
            "marathon_score": cell.marathon.score.mean,
            "ci_low": cell.marathon.score.ci_low,
            "ci_high": cell.marathon.score.ci_high,
            "n": cell.marathon.score.n,
            "over_faults": _summary(cell.marathon.over_faults),
            "stages": {stage: _summary(value) for stage, value in cell.marathon.stages.items()},
            "faults": cell.marathon.faults,
            "gated_runs": [score.run_id for score in cell.marathon.runs if score.gated],
        }
        for place, cell in places
    ]


def _summary(value: Estimate) -> dict[str, Any]:
    """An estimate without its inputs: a cell's faults run to hundreds, and each document's
    ``problems[].lifecycle`` holds them."""
    return {"mean": value.mean, "ci_low": value.ci_low, "ci_high": value.ci_high, "n": value.n}


def _estimate_json(value: Estimate) -> dict[str, Any]:
    return {
        "mean": value.mean,
        "ci_low": value.ci_low,
        "ci_high": value.ci_high,
        "n": value.n,
        "n_missing": value.n_missing,
        "values": list(value.values),
    }
