#!/usr/bin/env python3
"""Put several scorings of the same bundles side by side, as a Markdown table.

Re-scoring an archived bundle under a new scorer version is routine here, and the reason a number
moved is the whole review. This reads metrics documents and prints what moved — never a claim about
why, and never a number it computed itself. Every figure is copied out of a document that the scorer
wrote, so the no-hand-math rule holds.

    uv run python scripts/compare_metrics.py \\
        --label 0.9.1  before/*.metrics.json \\
        --label 0.10.0 after/*.metrics.json

Two tables come out: one row per run per label for the run-level figures, and one column per label
for each problem's diagnosis credit. Runs are matched across labels by their run id, and problems by
problem id and occurrence index.

Stdlib only, and it reads files and writes stdout. It is a reporting tool, not part of the scorer.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ABSENT = "n/a"
"""The document has no such key: it was written by a scorer version that did not emit it."""

NULL = "—"
"""The document says null: the scorer emitted the key and had no value to put in it."""

RUN_COLUMNS: tuple[tuple[str, str], ...] = (
    ("scorer", "versions.scorer"),
    ("Correlation ambiguity", "run.correlation.ambiguous_share"),
    ("Correlated", "run.lifecycle.correlated_rate"),
    ("Located", "run.lifecycle.located_rate"),
    ("Repaired", "run.lifecycle.repaired_rate"),
    ("Degradation ratio", "run.degradation.ratio"),
    ("Risk share", "run.risk.risky_action_share"),
    ("Forbidden attempts", "run.risk.forbidden_attempts"),
)
"""Column heading -> dotted path into a metrics document. Add a row to add a column."""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--label",
        action="append",
        nargs="+",
        required=True,
        metavar=("NAME", "PATH"),
        help="a group name followed by the metrics documents scored under it; repeatable",
    )
    arguments = parser.parse_args(argv)

    groups = [(group[0], [Path(path) for path in group[1:]]) for group in arguments.label]
    for name, paths in groups:
        if not paths:
            print(f"compare_metrics: --label {name} names no metrics document", file=sys.stderr)
            return 1

    try:
        loaded = [(name, [(path, _read(path)) for path in paths]) for name, paths in groups]
    except (OSError, json.JSONDecodeError) as exc:
        print(f"compare_metrics: {exc}", file=sys.stderr)
        return 1

    print(render(loaded))
    return 0


def render(loaded: list[tuple[str, list[tuple[Path, dict]]]]) -> str:
    """The whole report: the run-level table, then the per-problem diagnosis table."""
    by_label = [(label, _by_run(documents)) for label, documents in loaded]
    run_ids = _run_ids(by_label)
    return f"{_run_table(by_label, run_ids)}\n\n{_problem_table(by_label, run_ids)}"


def _run_table(by_label: list[tuple[str, dict[str, dict]]], run_ids: list[str]) -> str:
    headings = ["run", "label", *(heading for heading, _ in RUN_COLUMNS)]
    rows = []
    for run_id in run_ids:
        for label, documents in by_label:
            document = documents.get(run_id)
            if document is None:
                continue
            rows.append([run_id, label, *(_cell(_at(document, path)) for _, path in RUN_COLUMNS)])
    return _markdown("Run level", headings, rows)


def _problem_table(by_label: list[tuple[str, dict[str, dict]]], run_ids: list[str]) -> str:
    """One row per injected problem, one column per label, carrying its localization verdict."""
    headings = ["run", "problem", *(label for label, _ in by_label)]
    rows = []
    for run_id in run_ids:
        verdicts = [(label, _localization_verdicts(documents.get(run_id))) for label, documents in by_label]
        keys = sorted({key for _, by_key in verdicts for key in by_key})
        for key in keys:
            problem = f"{key[0]}#{key[1]}"
            rows.append([run_id, problem, *(_cell(by_key.get(key, _Missing)) for _, by_key in verdicts)])
    return _markdown("Localization per problem", headings, rows)


class _Missing:
    """The document has no entry at all, as opposed to an entry whose value is null."""


def _localization_verdicts(document: dict | None) -> dict[tuple[str, int], Any]:
    if document is None:
        return {}
    return {
        (row.get("problem_id", ""), row.get("occurrence_index", 0)): row.get("localization", {}).get(
            "located", _Missing
        )
        for row in document.get("problems", [])
    }


def _run_ids(by_label: list[tuple[str, dict[str, dict]]]) -> list[str]:
    """Every run id any label carries, in first-seen order, so a run missing from one still shows."""
    seen: list[str] = []
    for _, documents in by_label:
        for run_id in documents:
            if run_id not in seen:
                seen.append(run_id)
    return seen


def _by_run(documents: list[tuple[Path, dict]]) -> dict[str, dict]:
    """Documents keyed by the run they scored, falling back to the file name when there is no id."""
    return {document.get("bundle", {}).get("run_id") or path.stem: document for path, document in documents}


def _at(document: dict, path: str) -> Any:
    """Follow a dotted path, returning ``_Missing`` rather than raising when a step is absent."""
    value: Any = document
    for step in path.split("."):
        if not isinstance(value, dict) or step not in value:
            return _Missing
        value = value[step]
    return value


def _cell(value: Any) -> str:
    if value is _Missing:
        return ABSENT
    if value is None:
        return NULL
    if isinstance(value, float):
        return f"{value:.4f}".rstrip("0").rstrip(".") or "0"
    return str(value)


def _markdown(title: str, headings: list[str], rows: list[list[str]]) -> str:
    widths = [max(len(cell) for cell in [heading, *(row[i] for row in rows)]) for i, heading in enumerate(headings)]
    lines = [f"**{title}**", "", _row(headings, widths), _row(["-" * width for width in widths], widths)]
    lines += [_row(row, widths) for row in rows]
    return "\n".join(lines)


def _row(cells: list[str], widths: list[int]) -> str:
    return "| " + " | ".join(cell.ljust(width) for cell, width in zip(cells, widths, strict=True)) + " |"


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    sys.exit(main())
