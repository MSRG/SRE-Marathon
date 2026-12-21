"""Emitters: the machine-readable results document, the paper's tables, and the leaderboard row.

The CSVs are generated, never edited — the paper's build reads them directly, so a number in a
table and the same number in ``results.json`` cannot drift apart. Serialization is byte-stable:
the same input set writes the same bytes on any host, which is what makes an aggregation
re-runnable rather than merely repeatable.
"""

import csv
import logging
from io import StringIO
from pathlib import Path
from typing import Any

from analysis.inputs import ExcludedRun, excluded_rows
from scoring.output import to_json

logger = logging.getLogger("marathon.analysis.emit")

RESULTS_FILE = "results.json"
TABLES_DIR = "tables"

_ESTIMATE_COLUMNS = ("mean", "ci_low", "ci_high", "n", "n_missing")


def write_results(document: dict[str, Any], out_dir: Path) -> list[Path]:
    """Write ``results.json`` and every CSV table under ``out_dir``; return what was written."""
    out_dir.mkdir(parents=True, exist_ok=True)
    tables_dir = out_dir / TABLES_DIR
    tables_dir.mkdir(exist_ok=True)

    written = [_write(out_dir / RESULTS_FILE, to_json(document))]
    for name, rows in _tables(document).items():
        written.append(_write(tables_dir / f"{name}.csv", _csv(rows)))
    return written


def write_excluded(excluded: tuple[ExcludedRun, ...], out_dir: Path) -> Path:
    """Write only ``excluded_runs.csv``, for the run set that left nothing to aggregate.

    Whatever an earlier aggregation left under ``out_dir`` is removed first: a stale
    ``results.json`` beside a table saying every run was excluded would read as a result.
    """
    tables_dir = out_dir / TABLES_DIR
    tables_dir.mkdir(parents=True, exist_ok=True)
    for stale in (out_dir / RESULTS_FILE, *tables_dir.glob("*.csv")):
        if stale.is_file():
            stale.unlink()
            logger.warning("removed %s: nothing survived exclusion, so it no longer describes these inputs", stale)
    return _write(tables_dir / "excluded_runs.csv", _csv(excluded_rows(excluded)))


def _tables(document: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    return {
        "headline": _headline_rows(document),
        "leaderboard": _leaderboard_rows(document),
        "curves": _curve_rows(document),
        "problems": _problem_rows(document),
        "ablations": _ablation_rows(document),
        "degradation": list(document["degradation"]),
        "excluded_runs": _excluded_rows(document),
    }


def _headline_rows(document: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for cell in document["cells"]:
        for family, metrics in cell["families"].items():
            for key, value in metrics.items():
                rows.append(_cell_row(cell) | {"family": family, "metric": key} | _estimate_columns(value))
        rows.append(
            _cell_row(cell)
            | {"family": "marathon", "metric": "marathon_score"}
            | _estimate_columns(cell["marathon_score"])
        )
    return rows


def _leaderboard_rows(document: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for row in document["leaderboard"]:
        flat = {key: value for key, value in row.items() if key not in ("over_faults", "stages", "gated_runs")}
        flat |= {f"over_faults_{key}": value for key, value in row["over_faults"].items()}
        flat |= {f"{stage}_{key}": value for stage, block in row["stages"].items() for key, value in block.items()}
        rows.append(flat | {"gated_runs": " ".join(row["gated_runs"])})
    return rows


def _curve_rows(document: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        _cell_row(cell) | {"family": family, "occurrence_index": index, "metric": name} | _estimate_columns(value)
        for cell in document["cells"]
        for family, by_index in cell["curves"].items()
        for index, metrics in by_index.items()
        for name, value in metrics.items()
    ]


def _problem_rows(document: dict[str, Any]) -> list[dict[str, Any]]:
    return [_cell_row(cell) | row for cell in document["cells"] for row in cell["problems"]]


def _ablation_rows(document: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for ablation in document["ablations"]:
        head = {
            "agent_id": ablation["agent_id"],
            "condition": ablation["condition"],
            "control_agent_id": ablation["control_agent_id"],
        }
        if "unpaired" in ablation:
            rows.append(head | {"family": "", "metric": "", "unpaired": ablation["unpaired"]})
            continue
        for family, metrics in ablation["families"].items():
            for key, value in metrics.items():
                rows.append(head | {"family": family, "metric": key, "unpaired": ""} | _estimate_columns(value))
        rows.append(
            head
            | {"family": "marathon", "metric": "marathon_score", "unpaired": ""}
            | _estimate_columns(ablation["marathon_score"])
        )
    return rows


def _excluded_rows(document: dict[str, Any]) -> list[dict[str, Any]]:
    return list(document["inputs"]["excluded"])


def _cell_row(cell: dict[str, Any]) -> dict[str, Any]:
    return {"agent_id": cell["agent_id"], "condition": cell["condition"]}


def _estimate_columns(value: dict[str, Any]) -> dict[str, Any]:
    return {column: value[column] for column in _ESTIMATE_COLUMNS}


def _csv(rows: list[dict[str, Any]]) -> str:
    """Rows to CSV with a stable column order: first appearance, then anything a later row adds."""
    if not rows:
        return ""
    columns: list[str] = []
    for row in rows:
        columns.extend(key for key in row if key not in columns)

    buffer = StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns, lineterminator="\n", restval="")
    writer.writeheader()
    writer.writerows({key: _cell_value(value) for key, value in row.items()} for row in rows)
    return buffer.getvalue()


def _cell_value(value: Any) -> str:
    """Floats at the scorer's own precision, so a CSV cell and a JSON field read the same."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return f"{value:.6f}"
    return str(value)


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path
