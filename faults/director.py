"""Site-local Problem Director — run a schedule.yaml against an already-up cluster.

  uv run python -m faults.director \\
    --schedule runs/schedules/smoke-short.yaml \\
    --journal runs/schedules/smoke-short.jsonl

  uv run python -m faults.director --schedule ... --dry-run
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from faults.actuator import PreparedActuation, prepare
from faults.app_inventory import site_bindings
from faults.catalog import SINGLE_LEG_FAULT_KEYS, CatalogError
from faults.policy import DEFAULT_AUTO_RECOVER_S
from faults.taxonomy_weights import SITE_NAMESPACES

logger = logging.getLogger("mirage.faults.director")


class DirectorError(Exception):
    """Malformed schedule or Director run failure."""


@dataclass(frozen=True)
class Binding:
    site: str
    namespace: str
    targets: tuple[str, ...] = ()


@dataclass(frozen=True)
class ScheduleRow:
    problem_id: str
    fault_key: str
    category: str
    onset_s: float
    duration_s: float
    overlap_intent: str
    binding: Binding


@dataclass(frozen=True)
class ScheduleDoc:
    compression: float
    horizon_s: float
    seed: int
    rows: tuple[ScheduleRow, ...]
    raw_meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TimelineEvent:
    shift_s: float
    phase: str  # apply | revert
    injection_id: str
    seq: int


@dataclass
class InjectionState:
    injection_id: str
    problem_id: str
    fault_key: str
    category: str
    mechanism: str
    site: str
    namespace: str
    targets: tuple[str, ...]
    scheduled_onset_s: float
    scheduled_recover_after_s: float
    overlap_intent: str
    actuation: PreparedActuation
    status: str = "planned"
    applied_at_shift_s: float | None = None
    applied_at_utc: str | None = None
    recovery_started_at_shift_s: float | None = None
    recovery_started_at_utc: str | None = None
    recovered_at_shift_s: float | None = None
    recovered_at_utc: str | None = None
    error: str | None = None


class CompressedClock:
    """Maps shift-seconds to wall-seconds and sleeps to keep pace."""

    def __init__(
        self,
        compression: float,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if compression <= 0:
            raise ValueError("compression must be positive")
        self.compression = compression
        self._monotonic = monotonic
        self._sleep = sleep
        self._start: float | None = None

    def wall_for(self, shift_s: float) -> float:
        return shift_s / self.compression

    def start(self) -> None:
        self._start = self._monotonic()

    def now_shift(self) -> float:
        if self._start is None:
            raise RuntimeError("clock not started")
        return (self._monotonic() - self._start) * self.compression

    def sleep_until(self, shift_s: float) -> None:
        if self._start is None:
            raise RuntimeError("clock not started")
        remaining_wall = self.wall_for(shift_s) - (self._monotonic() - self._start)
        if remaining_wall > 0:
            self._sleep(remaining_wall)


def _utc() -> str:
    return datetime.now(UTC).isoformat()


def _unwind_on_termination(signum: int, _frame: object) -> None:
    """Turn SIGTERM into normal stack unwinding so active faults enter recovery."""
    raise SystemExit(128 + signum)


def _resolve_bindings(raw: dict[str, Any], index: int, app: str | None = None) -> list[Binding]:
    if not isinstance(raw, dict):
        raise DirectorError(f"schedule[{index}].binding must be a mapping")
    targets = tuple(str(t) for t in raw.get("targets") or ())
    if app and raw.get("app", app) != app:
        raise DirectorError(f"schedule[{index}]: binding application disagrees with the schedule or patch")
    app = raw.get("app") or app
    try:
        configured = site_bindings(app) if app else SITE_NAMESPACES
    except ValueError as exc:
        raise DirectorError(f"schedule[{index}]: {exc}") from exc
    site = str(raw.get("site") or "")
    if site == "both":
        namespaces = raw.get("namespaces")
        if namespaces:
            ns_list = [str(n) for n in namespaces]
            if len(ns_list) != 2 or len(set(ns_list)) != 2:
                raise DirectorError(f"schedule[{index}]: both requires two distinct namespaces")
            if app and ns_list != [configured.get("z-a"), configured.get("z-b")]:
                raise DirectorError(f"schedule[{index}]: namespaces do not match {app}'s z-a/z-b bindings")
            return [
                Binding(site="z-a", namespace=ns_list[0], targets=targets),
                Binding(site="z-b", namespace=ns_list[1], targets=targets),
            ]
        if not {"z-a", "z-b"} <= configured.keys():
            raise DirectorError(f"schedule[{index}]: both sites are not configured")
        return [Binding(site=zone, namespace=configured[zone], targets=targets) for zone in ("z-a", "z-b")]
    if site in configured:
        namespace = str(raw.get("namespace") or configured[site])
        if app and namespace != configured[site]:
            raise DirectorError(f"schedule[{index}]: namespace does not match {app}'s {site} binding")
        return [Binding(site=site, namespace=namespace, targets=targets)]
    if "namespace" in raw:
        namespace = str(raw["namespace"])
        if app and namespace not in configured.values():
            raise DirectorError(f"schedule[{index}]: namespace does not belong to {app}")
        inferred = next((s for s, ns in configured.items() if ns == namespace), "z-a")
        return [Binding(site=inferred, namespace=namespace, targets=targets)]
    raise DirectorError(f"schedule[{index}].binding needs site or namespace")


def load_schedule(path: Path | str) -> ScheduleDoc:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise DirectorError(f"{path}: expected a top-level mapping")
    raw_schedule = data.get("schedule")
    if not isinstance(raw_schedule, list) or not raw_schedule:
        raise DirectorError(f"{path}: schedule must be a non-empty list")

    rows: list[ScheduleRow] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_schedule):
        if not isinstance(raw, dict):
            raise DirectorError(f"schedule[{index}]: expected a mapping")
        problem_id = str(raw.get("problem_id") or "")
        fault_key = str(raw.get("fault_key") or "")
        if not problem_id or not fault_key:
            raise DirectorError(f"schedule[{index}]: problem_id and fault_key are required")
        if "onset_s" not in raw:
            raise DirectorError(f"schedule[{index}]: missing onset_s")
        duration = raw.get("duration_s")
        duration_s = float(DEFAULT_AUTO_RECOVER_S if duration is None else duration)
        patch_app = (
            "online-boutique"
            if fault_key.startswith("patch.OB-UPD-")
            else "train-ticket"
            if fault_key.startswith("patch.TT-UPD-")
            else None
        )
        app = data.get("app") or patch_app
        if patch_app and app != patch_app:
            raise DirectorError(f"schedule[{index}]: patch belongs to {patch_app}, not {app}")
        bindings = _resolve_bindings(raw["binding"], index, app) if "binding" in raw else []
        if not bindings:
            raise DirectorError(f"schedule[{index}]: missing binding")
        if len(bindings) > 1 and fault_key in SINGLE_LEG_FAULT_KEYS:
            raise DirectorError(f"schedule[{index}]: {fault_key} shares a cluster-wide lock; use one injection leg")
        for binding in bindings:
            leg_id = problem_id if len(bindings) == 1 else f"{problem_id}/{binding.site}"
            if leg_id in seen:
                raise DirectorError(f"duplicate injection id {leg_id!r}")
            seen.add(leg_id)
            rows.append(
                ScheduleRow(
                    problem_id=leg_id,
                    fault_key=fault_key,
                    category=str(raw.get("category") or ""),
                    onset_s=float(raw["onset_s"]),
                    duration_s=duration_s,
                    overlap_intent=str(raw.get("overlap_intent") or "independent"),
                    binding=binding,
                )
            )

    meta = {k: v for k, v in data.items() if k != "schedule"}
    return ScheduleDoc(
        compression=float(data.get("compression") or 1.0),
        horizon_s=float(data.get("horizon_s") or 0.0),
        seed=int(data.get("seed") or 0),
        rows=tuple(rows),
        raw_meta=meta,
    )


def build_timeline(rows: tuple[ScheduleRow, ...]) -> list[TimelineEvent]:
    events: list[TimelineEvent] = []
    seq = 0
    for row in rows:
        events.append(TimelineEvent(row.onset_s, "apply", row.problem_id, seq))
        seq += 1
        events.append(TimelineEvent(row.onset_s + row.duration_s, "revert", row.problem_id, seq))
        seq += 1
    events.sort(key=lambda e: (e.shift_s, e.seq))
    return events


def _journal_line(path: Path | None, event: dict[str, object]) -> None:
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, sort_keys=True) + "\n")


def _state_payload(state: InjectionState, phase: str, shift_s: float) -> dict[str, object]:
    return {
        "kind": "injection",
        "event": phase,
        "shift_s": shift_s,
        "injection_id": state.injection_id,
        "problem_id": state.problem_id,
        "fault_key": state.fault_key,
        "category": state.category,
        "mechanism": state.mechanism,
        "binding": {
            "site": state.site,
            "namespace": state.namespace,
            "targets": list(state.targets),
        },
        "scheduled_onset_s": state.scheduled_onset_s,
        "scheduled_recover_after_s": state.scheduled_recover_after_s,
        "overlap_intent": state.overlap_intent,
        "status": state.status,
        "applied_at_shift_s": state.applied_at_shift_s,
        "applied_at_utc": state.applied_at_utc,
        "recovery_started_at_shift_s": state.recovery_started_at_shift_s,
        "recovery_started_at_utc": state.recovery_started_at_utc,
        "recovered_at_shift_s": state.recovered_at_shift_s,
        "recovered_at_utc": state.recovered_at_utc,
        "error": state.error,
        "plan": state.actuation.plan,
        "delta": dict(state.actuation.delta),
    }


def run_director(
    doc: ScheduleDoc,
    *,
    journal_path: Path | None,
    dry_run: bool = False,
    compression: float | None = None,
    clock: CompressedClock | None = None,
) -> list[dict[str, object]]:
    """Execute the schedule; return journaled events (excluding the meta header)."""
    compression_value = doc.compression if compression is None else compression
    clock = clock or CompressedClock(compression_value)

    states: dict[str, InjectionState] = {}
    try:
        for row in doc.rows:
            actuation = prepare(
                row.fault_key,
                namespace=row.binding.namespace,
                targets=row.binding.targets,
                category=row.category,
                dry_run=dry_run,
            )
            states[row.problem_id] = InjectionState(
                injection_id=row.problem_id,
                problem_id=row.problem_id.split("/", 1)[0],
                fault_key=row.fault_key,
                category=actuation.category,
                mechanism=actuation.mechanism,
                site=row.binding.site,
                namespace=row.binding.namespace,
                targets=row.binding.targets,
                scheduled_onset_s=row.onset_s,
                scheduled_recover_after_s=row.duration_s,
                overlap_intent=row.overlap_intent,
                actuation=actuation,
            )
    except CatalogError as exc:
        raise DirectorError(str(exc)) from exc

    if journal_path is not None and journal_path.exists():
        journal_path.unlink()

    timing_mode = str(doc.raw_meta.get("timing_mode") or "scheduled")
    if timing_mode not in {"scheduled", "serial-after-apply"}:
        raise DirectorError(f"unknown timing_mode {timing_mode!r}")
    meta = {
        "schema_version": 2,
        "kind": "meta",
        "director": "faults.director",
        "dry_run": dry_run,
        "compression": compression_value,
        "timing_mode": timing_mode,
        "horizon_s": doc.horizon_s,
        "seed": doc.seed,
        "n_injections": len(states),
        "started_at_utc": _utc(),
    }
    _journal_line(journal_path, meta)

    emitted: list[dict[str, object]] = []
    active: list[str] = []

    def actual_shift(fallback: float) -> float:
        try:
            return clock.now_shift()
        except RuntimeError:
            return fallback

    def emit(state: InjectionState, phase: str, shift_s: float) -> None:
        payload = _state_payload(state, phase, shift_s)
        _journal_line(journal_path, payload)
        emitted.append(payload)

    def do_apply(injection_id: str, shift_s: float) -> None:
        state = states[injection_id]
        # Register before entering the actuator. A termination signal can arrive after the
        # rollout returns but before the bookkeeping below; the finalizer must still see that
        # injection and recover it. An ordinary apply failure also remains registered so the
        # scheduled/final recovery can make a best-effort rollback of any partial apply.
        active.append(injection_id)
        try:
            result = state.actuation.apply()
            if isinstance(result, dict) and result:
                state.actuation.delta["images"] = dict(result)
            completed_shift = actual_shift(shift_s)
            state.status = "active"
            state.applied_at_shift_s = completed_shift
            state.applied_at_utc = _utc()
            logger.info(
                "applied %s %s/%s at shift_s=%.3f",
                injection_id,
                state.site,
                state.namespace,
                completed_shift,
            )
        except Exception as exc:
            completed_shift = actual_shift(shift_s)
            state.status = "failed"
            state.applied_at_shift_s = completed_shift
            state.applied_at_utc = _utc()
            state.error = str(exc)
            logger.error(
                "apply failed for %s %s/%s: %s",
                injection_id,
                state.site,
                state.namespace,
                exc,
            )
        emit(state, "apply", completed_shift)

    def do_revert(injection_id: str, shift_s: float) -> None:
        if injection_id not in active:
            return
        state = states[injection_id]
        state.recovery_started_at_shift_s = actual_shift(shift_s)
        state.recovery_started_at_utc = _utc()
        try:
            result = state.actuation.revert()
            if isinstance(result, dict) and result:
                state.actuation.delta["recovered_images"] = dict(result)
            completed_shift = actual_shift(shift_s)
            state.status = "recovered"
            state.recovered_at_shift_s = completed_shift
            state.recovered_at_utc = _utc()
            active.remove(injection_id)
            logger.info(
                "recovered %s %s/%s at shift_s=%.3f",
                injection_id,
                state.site,
                state.namespace,
                completed_shift,
            )
        except Exception as exc:
            completed_shift = actual_shift(shift_s)
            state.status = "revert_failed"
            state.recovered_at_shift_s = completed_shift
            state.recovered_at_utc = _utc()
            state.error = str(exc)
            logger.error(
                "revert failed for %s %s/%s: %s",
                injection_id,
                state.site,
                state.namespace,
                exc,
            )
        emit(state, "revert", completed_shift)

    events = build_timeline(doc.rows)
    try:
        if timing_mode == "serial-after-apply":
            if any(row.onset_s < 0 for row in doc.rows):
                raise DirectorError("serial-after-apply does not support negative onset_s")
            clock.start()
            for row in doc.rows:
                clock.sleep_until(row.onset_s)
                do_apply(row.problem_id, clock.now_shift())
                state = states[row.problem_id]
                if state.status == "failed":
                    raise DirectorError(f"apply failed for {row.problem_id}; campaign stopped")
                if row.problem_id in active and state.applied_at_shift_s is not None:
                    clock.sleep_until(state.applied_at_shift_s + row.duration_s)
                    do_revert(row.problem_id, clock.now_shift())
                    if state.status == "revert_failed":
                        raise DirectorError(f"recovery failed for {row.problem_id}; campaign stopped")
        else:
            for event in (e for e in events if e.shift_s < 0):
                if event.phase == "apply":
                    do_apply(event.injection_id, event.shift_s)
                else:
                    do_revert(event.injection_id, event.shift_s)
                    if states[event.injection_id].status == "revert_failed":
                        raise DirectorError(f"recovery failed for {event.injection_id}; campaign stopped")

            clock.start()
            for event in (e for e in events if e.shift_s >= 0):
                clock.sleep_until(event.shift_s)
                now = clock.now_shift()
                if event.phase == "apply":
                    do_apply(event.injection_id, now)
                else:
                    do_revert(event.injection_id, now)
                    if states[event.injection_id].status == "revert_failed":
                        raise DirectorError(f"recovery failed for {event.injection_id}; campaign stopped")
    finally:
        try:
            end_shift = doc.horizon_s if doc.horizon_s > 0 else clock.now_shift()
        except RuntimeError:
            end_shift = doc.horizon_s
        for injection_id in reversed(list(active)):
            do_revert(injection_id, end_shift)
        _journal_line(
            journal_path,
            {
                "kind": "meta",
                "event": "close",
                "finished_at_utc": _utc(),
                "n_events": len(emitted),
            },
        )

    return emitted


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schedule", type=Path, required=True)
    parser.add_argument("--journal", type=Path, default=None, help="JSONL control-plane journal path")
    parser.add_argument("--dry-run", action="store_true", help="validate + timeline; no cluster calls")
    parser.add_argument("--compression", type=float, default=None, help="override schedule compression")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    signal.signal(signal.SIGTERM, _unwind_on_termination)

    doc = load_schedule(args.schedule)
    journal = args.journal
    if journal is None and not args.dry_run:
        journal = Path("runs/director") / f"{args.schedule.stem}.jsonl"

    emitted = run_director(
        doc,
        journal_path=journal,
        dry_run=args.dry_run,
        compression=args.compression,
    )
    applied = sum(1 for e in emitted if e["event"] == "apply" and e["status"] == "active")
    failed = sum(1 for e in emitted if e["event"] == "apply" and e["status"] == "failed")
    recovered = sum(1 for e in emitted if e["event"] == "revert" and e["status"] == "recovered")
    recovery_failed = sum(1 for e in emitted if e["event"] == "revert" and e["status"] == "revert_failed")
    mode = "dry-run " if args.dry_run else ""
    print(
        f"director {mode}complete: {applied} applied, {failed} failed, "
        f"{recovered} recovered, {recovery_failed} recovery failures; {len(doc.rows)} scheduled legs"
    )
    if journal is not None:
        print(f"journal: {journal}")
    complete = applied == len(doc.rows) and recovered == len(doc.rows)
    return 0 if complete and failed == 0 and recovery_failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
