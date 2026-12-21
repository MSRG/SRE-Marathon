"""ORBIT's state schema over the harness-owned workspace contract."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from baselines.common.workspace import WorkspaceDataError, WorkspaceRoot
from baselines.orbit.schemas import SCHEMA_VERSION, JsonObject, OrbitState, SchemaError


class WorkspaceError(RuntimeError):
    """Base exception for workspace failures."""


class WorkspaceCorruptionError(WorkspaceError):
    """Raised when a durable workspace artifact cannot be decoded."""


class Workspace:
    """Persist ORBIT state, projections, ledger data, and append-only events."""

    def __init__(self, root: str | Path | WorkspaceRoot):
        self.storage = root if isinstance(root, WorkspaceRoot) else WorkspaceRoot(root)
        self.root = self.storage.path
        self.checkpoint_path = self.storage.file("checkpoint.json")
        self.agenda_path = self.storage.file("agenda.json")
        self.incidents_path = self.storage.file("incidents.json")
        self.ledger_path = self.storage.file("ledger.json")
        self.events_path = self.storage.file("events.jsonl")

    @classmethod
    def from_environment(cls) -> Workspace:
        """Use exactly the private workspace the harness injected for this run."""
        return cls(WorkspaceRoot.from_environment())

    def initialize(self, state: OrbitState | None = None) -> OrbitState:
        """Create missing workspace artifacts without replacing existing state."""
        if self.checkpoint_path.exists():
            initial_state = self.load_state()
            # agenda/incidents are non-authoritative projections.
            self._save_projections(initial_state)
        else:
            initial_state = state or OrbitState()
            self.save_state(initial_state)
        if not self.ledger_path.exists():
            self.save_ledger({})
        self.storage.touch(self.events_path)
        return initial_state

    def load_state(self) -> OrbitState:
        if not self.checkpoint_path.exists():
            return OrbitState()
        data = self._read_json(self.checkpoint_path)
        try:
            return OrbitState.from_dict(data)
        except (KeyError, TypeError, ValueError, SchemaError) as exc:
            raise WorkspaceCorruptionError(f"invalid ORBIT checkpoint {self.checkpoint_path}: {exc}") from exc

    def save_state(self, state: OrbitState) -> None:
        """Save the authoritative checkpoint, then its inspectable projections."""
        self._atomic_write_json(self.checkpoint_path, state.to_dict())
        self._save_projections(state)

    def _save_projections(self, state: OrbitState) -> None:
        self._atomic_write_json(
            self.agenda_path,
            {
                "schema_version": SCHEMA_VERSION,
                "revision": state.revision,
                "agenda": [task.to_dict() for task in state.agenda],
            },
        )
        self._atomic_write_json(
            self.incidents_path,
            {
                "schema_version": SCHEMA_VERSION,
                "revision": state.revision,
                "incidents": [incident.to_dict() for incident in state.incidents],
            },
        )

    def load_ledger(self) -> JsonObject:
        if not self.ledger_path.exists():
            return {}
        data = self._read_json(self.ledger_path)
        version = data.get("schema_version", SCHEMA_VERSION)
        if version != SCHEMA_VERSION:
            raise WorkspaceCorruptionError(f"unsupported ledger schema version {version!r} in {self.ledger_path}")
        ledger = data.get("ledger", {})
        if not isinstance(ledger, dict):
            raise WorkspaceCorruptionError(f"ledger must be an object in {self.ledger_path}")
        return dict(ledger)

    def save_ledger(self, ledger: Mapping[str, Any]) -> None:
        self._atomic_write_json(
            self.ledger_path,
            {"schema_version": SCHEMA_VERSION, "ledger": dict(ledger)},
        )

    def append_event(self, event: Mapping[str, Any]) -> None:
        """Append one JSON event with one OS write, then force it to disk."""
        try:
            self.storage.append_json(self.events_path, event)
        except OSError as exc:
            raise WorkspaceError(f"could not append {self.events_path}: {exc}") from exc

    def read_events(self) -> list[JsonObject]:
        try:
            return self.storage.read_json_lines(self.events_path)
        except WorkspaceDataError as exc:
            raise WorkspaceCorruptionError(str(exc)) from exc

    def _read_json(self, path: Path) -> JsonObject:
        try:
            return self.storage.read_json(path)
        except WorkspaceDataError as exc:
            raise WorkspaceCorruptionError(str(exc)) from exc

    def _atomic_write_json(self, path: Path, data: Mapping[str, Any]) -> None:
        self.storage.atomic_write_json(path, data)
