"""Write run records and seal bundle files at tick boundaries."""

import json
import logging
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from harness.clock import EpisodeClock
from harness.errors import RecorderError
from scoring.bundle import seal_for
from scoring.records import (
    SCHEMA_VERSION,
    Alert,
    AuditRecord,
    Event,
    LedgerEntry,
    LlmCall,
    MappingClaim,
    Probe,
    RcaClaim,
    Record,
    Snapshot,
    StatusClaim,
)

logger = logging.getLogger("marathon.harness.recorder")

FILES: dict[type[Record], str] = {
    LedgerEntry: "ledger.jsonl",
    Alert: "alerts.jsonl",
    Probe: "probes.jsonl",
    Event: "events.jsonl",
    AuditRecord: "audit.jsonl",
    LlmCall: "llm.jsonl",
    MappingClaim: "claims.jsonl",
    RcaClaim: "claims.jsonl",
    StatusClaim: "claims.jsonl",
}
"""Record type to bundle-relative file."""


@dataclass(frozen=True)
class BundleHeader:
    """The manifest fields that are fixed when the episode starts."""

    run_id: str
    seed: int
    agent_id: str
    schedule_hash: str
    tick_interval_s: float
    benchmark_release: str
    library: str
    rule_pack: str
    app: str
    run_role: str | None = None
    execution_mode: str | None = None
    planned_occurrences: int | None = None
    workload_fingerprint: str | None = None
    loaded_rule_ids: tuple[str, ...] = ()


class Recorder:
    """The single writer for one bundle directory."""

    def __init__(self, bundle_dir: Path, header: BundleHeader, clock: EpisodeClock) -> None:
        self._dir = bundle_dir
        self._header = header
        self._clock = clock
        self._lock = threading.RLock()
        self._buffers: dict[str, list[str]] = {name: [] for name in set(FILES.values())}
        self._pending_snapshots: list[Snapshot] = []
        self._closed_tick: int | None = None
        self._sealed = False

        if (bundle_dir / "manifest.json").exists():
            raise RecorderError(
                f"{bundle_dir}: a bundle already exists here. Recording into it would append this "
                "run behind the last one and leave neither loadable; pass a different run id."
            )
        self._dir.mkdir(parents=True, exist_ok=True)
        (self._dir / "snapshots").mkdir(exist_ok=True)
        (self._dir / "series").mkdir(exist_ok=True)
        for name in self._buffers:
            (self._dir / name).touch()
        self._write_manifest()

    @property
    def path(self) -> Path:
        return self._dir

    def fired_alert_ids(self) -> frozenset[str]:
        """Alert ids already written for this run, including records still buffered this tick."""
        with self._lock:
            return frozenset(str(record["alert_id"]) for record in self._records("alerts.jsonl"))

    def published_incident_ids(self) -> frozenset[str]:
        """Incident ids named by a mapping claim already written for this run."""
        with self._lock:
            ids: set[str] = set()
            for record in self._records("claims.jsonl"):
                if record.get("kind") != "mapping":
                    continue
                mapping = record.get("mapping")
                if isinstance(mapping, dict):
                    ids.update(str(incident_id) for incident_id in mapping)
            return frozenset(ids)

    def _records(self, name: str) -> list[dict]:
        """Records of one bundle file, durable lines first and the open tick's buffer after."""
        records: list[dict] = []
        path = self._dir / name
        if path.is_file():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    records.append(json.loads(line))
        for line in self._buffers.get(name, []):
            records.append(json.loads(line))
        return records

    def append[T: Record](self, build: Callable[[float], T]) -> T:
        """Stamp and buffer one record, and return it."""
        with self._lock:
            self._refuse_if_sealed()
            record = build(self._clock.now_s())
            name = FILES.get(type(record))
            if name is None:
                raise RecorderError(f"no bundle file for record type {type(record).__name__}")
            self._buffers[name].append(record.model_dump_json())
            return record

    def add_snapshot(self, build: Callable[[float], Snapshot]) -> Snapshot:
        """Stamp and buffer one state snapshot."""
        with self._lock:
            self._refuse_if_sealed()
            snapshot = build(self._clock.now_s())
            self._pending_snapshots.append(snapshot)
            return snapshot

    def close_tick(self, tick: int) -> None:
        """Make everything buffered so far durable, then reseal."""
        with self._lock:
            self._refuse_if_sealed()
            if tick == self._closed_tick and not self._buffered():
                logger.debug("tick %d is already closed and nothing has been recorded since", tick)
                return
            try:
                self._flush()
                self._closed_tick = tick
            finally:
                self._write_manifest()
            logger.debug("tick %d sealed into %s", tick, self._dir)

    def write_series(self, series: dict[str, str]) -> None:
        """Replace the scored series and reseal."""
        with self._lock:
            self._refuse_if_sealed()
            for name, text in series.items():
                self._write_text(self._dir / "series" / name, text)
            self._write_manifest()

    def seal(self) -> Path:
        """Make everything still buffered durable, then close the bundle to further writes."""
        with self._lock:
            self._refuse_if_sealed()
            try:
                self._flush()
                self._sealed = True
            finally:
                self._write_manifest()
        logger.info("sealed bundle %s", self._dir)
        return self._dir

    def _flush(self) -> None:
        """Make every buffered record and snapshot durable, clearing a buffer only once it is."""
        for name, lines in self._buffers.items():
            if lines:
                self._append_lines(self._dir / name, lines)
                lines.clear()
        while self._pending_snapshots:
            snapshot = self._pending_snapshots[0]
            self._write_json(self._dir / "snapshots" / f"{snapshot.snapshot_id}.json", snapshot.model_dump())
            self._pending_snapshots.pop(0)

    def _buffered(self) -> bool:
        return bool(self._pending_snapshots) or any(self._buffers.values())

    def _refuse_if_sealed(self) -> None:
        """Refuse a write to a sealed bundle, and log the refusal as well as raising it."""
        if self._sealed:
            message = f"{self._dir}: the bundle is sealed; no file in a sealed bundle is ever rewritten"
            logger.error(message)
            raise RecorderError(message)

    def _write_manifest(self) -> None:
        manifest = {
            "run_id": self._header.run_id,
            "seed": self._header.seed,
            "agent_id": self._header.agent_id,
            "run_role": self._header.run_role,
            "execution_mode": self._header.execution_mode,
            "planned_occurrences": self._header.planned_occurrences,
            "clock_epoch": self._clock.epoch_iso,
            "schedule_hash": self._header.schedule_hash,
            "workload_fingerprint": self._header.workload_fingerprint,
            "loaded_rule_ids": list(self._header.loaded_rule_ids),
            "versions": {
                "benchmark_release": self._header.benchmark_release,
                "bundle_schema": SCHEMA_VERSION,
                "library": self._header.library,
                "rule_pack": self._header.rule_pack,
                "app": self._header.app,
            },
            "tick_interval_s": self._header.tick_interval_s,
            "horizon_s": round(self._clock.now_s(), 6),
            "seal": seal_for(self._dir),
            "sealed": self._sealed,
        }
        self._write_json(self._dir / "manifest.json", manifest)

    def _append_lines(self, path: Path, lines: list[str]) -> None:
        """Append whole lines, or leave the file at the length it had."""
        length = path.stat().st_size
        try:
            with path.open("a", encoding="utf-8") as handle:
                handle.write("".join(line + "\n" for line in lines))
                handle.flush()
                os.fsync(handle.fileno())
        except OSError:
            os.truncate(path, length)
            raise

    def _write_json(self, path: Path, payload: dict) -> None:
        self._write_text(path, json.dumps(payload, indent=2, sort_keys=True) + "\n")

    def _write_text(self, path: Path, text: str) -> None:
        """Replace a file atomically, so a kill mid-write cannot leave it half-written."""
        temporary = path.with_suffix(path.suffix + ".tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
