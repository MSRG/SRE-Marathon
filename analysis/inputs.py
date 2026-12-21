"""Loading and admitting stage-2 metrics documents.

Two rules live here, and both are honesty rules rather than conveniences. Documents that do not
share their version axes are refused rather than averaged. Runs that failed
are excluded from every statistic *and* named in the output, so a quietly dropped run cannot
improve a published number.
"""

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from analysis.errors import CellError, InputError, NothingToAggregate, VersionAxisError
from scoring.records import MODEL_FREE_AGENTS

logger = logging.getLogger("marathon.analysis.inputs")

DEFAULT_CONDITION = "default"
"""The condition of a run the index says nothing about — a single-backbone grid needs no index."""

COMPARABLE_AXES = ("benchmark_release", "scorer", "alias_table_sha256", "release_sha256")
"""Axes that must agree across an input set.

``bundle_schema`` is deliberately absent: re-scoring an archived bundle under today's scorer is
expected, and it leaves the older schema in the document. What that bundle's schema was does not
change what its numbers mean.

``release_sha256`` digests the whole release a document was scored against.
``alias_table_sha256`` digests that release's alias table. Both must agree before the runs are
averaged.
"""


@dataclass(frozen=True)
class RunDocument:
    """One scored run, as the aggregator reads it."""

    path: Path
    run_id: str
    agent_id: str
    seed: int
    condition: str
    sealed: bool | None
    run_role: str | None
    execution_mode: str | None
    planned_occurrences: int | None
    ledger_entries: int | None
    metering: tuple[str, ...] | None
    versions: dict[str, str]
    run: dict[str, Any]
    """The document's ``run`` block: the metric families, already computed."""
    problems: list[dict[str, Any]]
    flags: dict[str, list[str]]

    @property
    def cell(self) -> tuple[str, str]:
        return (self.agent_id, self.condition)


@dataclass(frozen=True)
class ExcludedRun:
    """A run that was loaded, found unusable, and is reported rather than forgotten."""

    run_id: str
    path: Path
    reason: str


def portable_path(path: Path) -> str:
    """The document's path as a reader would type it, not as the filesystem resolved it.

    A path under the working directory is written relative to it, so the same documents aggregated
    from two checkouts of the repository give the same bytes — the committed goldens are checked
    byte for byte, and an absolute path would pin them to one machine's directory layout.
    """
    try:
        return path.resolve().relative_to(Path.cwd()).as_posix()
    except ValueError:
        return path.as_posix()


def excluded_rows(excluded: tuple[ExcludedRun, ...]) -> list[dict[str, str]]:
    """The one shape an excluded run is reported in, whether or not anything else survived."""
    return [{"run_id": run.run_id, "path": portable_path(run.path), "reason": run.reason} for run in excluded]


@dataclass(frozen=True)
class RunIndex:
    """Per-run metadata that a metrics document cannot carry.

    The backbone a run used is a property of the campaign, not of the bundle, so the grid names it
    here. Controls are declared rather than guessed from agent ids, because a mispaired ablation
    delta is a wrong number that looks right.
    """

    conditions: dict[str, str] = field(default_factory=dict)
    excluded: dict[str, str] = field(default_factory=dict)
    controls: dict[str, str] = field(default_factory=dict)
    release: str | None = None


@dataclass(frozen=True)
class InputSet:
    """Everything one aggregation run is allowed to speak about."""

    runs: tuple[RunDocument, ...]
    excluded: tuple[ExcludedRun, ...]
    versions: dict[str, Any]
    controls: dict[str, str]


def load_index(path: Path) -> RunIndex:
    """Read a run index; its keys are run ids, and every field is optional."""
    document = _read_yaml(path)
    if not isinstance(document, dict):
        raise InputError(f"{path}: a run index must be a mapping")
    return RunIndex(
        conditions={str(k): str(v) for k, v in (document.get("conditions") or {}).items()},
        excluded={str(k): str(v) for k, v in (document.get("excluded") or {}).items()},
        controls={str(k): str(v) for k, v in (document.get("controls") or {}).items()},
        release=document.get("release"),
    )


def load_inputs(paths: list[Path], index: RunIndex | None = None) -> InputSet:
    """Load every metrics document, admit the usable ones, and refuse an incomparable set."""
    index = index or RunIndex()
    if not paths:
        raise InputError("no metrics documents were given")

    admitted: list[RunDocument] = []
    excluded: list[ExcludedRun] = []
    for path in sorted(set(paths)):
        document = _load_document(path)
        run = _read_run(path, document, index)
        reason = _exclusion_reason(run, index)
        if reason:
            logger.info("excluding %s: %s", run.run_id, reason)
            excluded.append(ExcludedRun(run_id=run.run_id, path=path, reason=reason))
        else:
            admitted.append(run)

    if not admitted:
        raise NothingToAggregate(tuple(sorted(excluded, key=lambda run: run.run_id)))

    versions = _reconcile(admitted, index)
    _refuse_repeated_seeds(admitted)
    return InputSet(
        runs=tuple(admitted),
        excluded=tuple(sorted(excluded, key=lambda run: run.run_id)),
        versions=versions,
        controls=dict(index.controls),
    )


def _load_document(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise InputError(f"{path}: no such metrics document")
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise InputError(f"{path}: not valid JSON ({exc})") from exc
    if not isinstance(document, dict):
        raise InputError(f"{path}: a metrics document must be a JSON object")
    return document


def _read_run(path: Path, document: dict[str, Any], index: RunIndex) -> RunDocument:
    bundle = _section(path, document, "bundle")
    versions = _section(path, document, "versions")
    run = _section(path, document, "run")
    for key in ("run_id", "agent_id", "seed"):
        if bundle.get(key) is None:
            raise InputError(f"{path}: bundle.{key} is missing; this is not a scored run")

    run_id = str(bundle["run_id"])
    return RunDocument(
        path=path,
        run_id=run_id,
        agent_id=str(bundle["agent_id"]),
        seed=int(bundle["seed"]),
        condition=index.conditions.get(run_id, DEFAULT_CONDITION),
        sealed=bundle.get("sealed"),
        run_role=_optional_str(bundle.get("run_role")),
        execution_mode=_optional_str(bundle.get("execution_mode")),
        planned_occurrences=_optional_int(bundle.get("planned_occurrences")),
        ledger_entries=_optional_int(bundle.get("ledger_entries")),
        metering=_metering(run),
        versions={str(k): str(v) for k, v in versions.items()},
        run=run,
        problems=list(document.get("problems") or []),
        flags={str(k): list(v) for k, v in (document.get("flags") or {}).items()},
    )


def _section(path: Path, document: dict[str, Any], name: str) -> dict[str, Any]:
    section = document.get(name)
    if not isinstance(section, dict):
        raise InputError(f"{path}: missing the '{name}' section; is this a metrics document?")
    return section


def _exclusion_reason(run: RunDocument, index: RunIndex) -> str | None:
    """Why this run may not enter a public statistic, or None if it may.

    A missing identity field is unknown, and unknown is not an evaluated live run. ``agent_id``
    alone does not decide: a null reference may still be named ``react``.
    """
    declared = index.excluded.get(run.run_id)
    if declared:
        return declared
    return _board_reason(run)


def _board_reason(run: RunDocument) -> str | None:
    """The public-board gate. A run that fails it is named in the excluded list."""
    if run.run_role is None or run.execution_mode is None or run.planned_occurrences is None:
        return "run identity is unknown"
    if run.run_role != "evaluated":
        return f"run_role is {run.run_role}, not evaluated"
    if run.execution_mode != "live":
        return f"execution_mode is {run.execution_mode}, not live"
    if run.sealed is not True:
        return "bundle not sealed: the run stopped before its horizon"
    if run.ledger_entries is None:
        return "ledger length is unknown"
    if run.ledger_entries != run.planned_occurrences:
        return f"ledger has {run.ledger_entries} entries, planned {run.planned_occurrences}"
    for flag in ("agent_launch_failed", "injection_failed", "incomplete_schedule"):
        detail = run.flags.get(flag) or []
        if detail:
            return f"{flag}: {'; '.join(str(item) for item in detail)}"
    if run.agent_id not in MODEL_FREE_AGENTS:
        if run.metering is None:
            return "model metering is unknown"
        if any(mode != "upstream" for mode in run.metering):
            return "a model call was not metered upstream"
    return None


def _optional_str(value: object) -> str | None:
    return None if value is None else str(value)


def _optional_int(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


def _metering(run_block: dict[str, Any]) -> tuple[str, ...] | None:
    cost = run_block.get("cost")
    if not isinstance(cost, dict) or "metering" not in cost:
        return None
    listed = cost["metering"]
    if not isinstance(listed, list):
        return ("invalid",)
    return tuple(str(item) for item in listed)


def _reconcile(runs: list[RunDocument], index: RunIndex) -> dict[str, Any]:
    """The version axes this input set shares, or a refusal naming the disagreement."""
    axes: dict[str, Any] = {}
    for axis in COMPARABLE_AXES:
        values = {run.versions.get(axis, "unset") for run in runs}
        if len(values) > 1:
            offenders = ", ".join(f"{run.run_id}={run.versions.get(axis, 'unset')}" for run in runs)
            raise VersionAxisError(
                f"refusing to aggregate across {axis}: {sorted(values)} — a table may not span it ({offenders})"
            )
        axes[axis] = values.pop()

    if index.release and index.release != axes["benchmark_release"]:
        raise VersionAxisError(
            f"the run index declares release {index.release!r}, but the documents are {axes['benchmark_release']!r}"
        )
    axes["bundle_schema"] = sorted({run.versions.get("bundle_schema", "unset") for run in runs})
    return axes


def _refuse_repeated_seeds(runs: list[RunDocument]) -> None:
    """One run per (agent, condition, seed): a repeated seed is a re-run, and re-runs are a choice.

    Silently keeping both would weight that seed twice; silently keeping one would be the quiet
    reissue of a published number. The grid says which one it meant, in the index.
    """
    seen: dict[tuple[str, str, int], str] = {}
    for run in runs:
        key = (*run.cell, run.seed)
        if key in seen:
            raise CellError(
                f"cell {key[0]}/{key[1]} has two runs at seed {key[2]}: {seen[key]} and {run.run_id}; "
                "exclude one in the run index"
            )
        seen[key] = run.run_id


def _read_yaml(path: Path) -> Any:
    if not path.is_file():
        raise InputError(f"{path}: no such run index")
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise InputError(f"{path}: not valid YAML ({exc})") from exc
