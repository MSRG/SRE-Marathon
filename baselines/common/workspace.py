"""What an agent remembers between one five-minute invocation and the next."""

import json
import logging
import os
import tempfile
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger("marathon.baselines.workspace")

CHECKPOINT = "checkpoint.json"
WORKSPACE_ENV = "MARATHON_WORKSPACE"


class WorkspaceContractError(RuntimeError):
    """The harness did not provide a usable private workspace."""


class WorkspaceDataError(RuntimeError):
    """A workspace artifact was not the JSON shape its owner expected."""


class WorkspaceRoot:
    """The agent-side handle to the one directory the harness owns for this run."""

    def __init__(self, path: str | Path):
        candidate = Path(path).expanduser()
        try:
            resolved = candidate.resolve(strict=True)
        except OSError as exc:
            raise WorkspaceContractError(f"the harness workspace does not exist: {candidate}") from exc
        if not resolved.is_dir():
            raise WorkspaceContractError(f"the harness workspace is not a directory: {resolved}")
        self.path = resolved

    @classmethod
    def from_environment(cls, environment: Mapping[str, str] | None = None) -> "WorkspaceRoot":
        values = os.environ if environment is None else environment
        raw = values.get(WORKSPACE_ENV, "").strip()
        if not raw:
            raise WorkspaceContractError(f"{WORKSPACE_ENV} must be set by the harness")
        return cls(raw)

    def directory(self, name: str, *, create: bool = False) -> "WorkspaceRoot":
        path = self._target(name)
        if create:
            path.mkdir(mode=0o700, parents=False, exist_ok=True)
        return WorkspaceRoot(path)

    def file(self, name: str) -> Path:
        return self._target(name)

    def touch(self, path: str | Path) -> None:
        target = self._target(path)
        target.touch(mode=0o600, exist_ok=True)

    def read_json(self, path: str | Path) -> dict[str, Any]:
        target = self._target(path)
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise WorkspaceDataError(f"could not read valid JSON from {target}: {exc}") from exc
        if not isinstance(data, dict):
            raise WorkspaceDataError(f"expected a JSON object in {target}")
        return data

    def read_json_lines(self, path: str | Path) -> list[dict[str, Any]]:
        target = self._target(path)
        if not target.exists():
            return []
        records: list[dict[str, Any]] = []
        for line_number, line in enumerate(target.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise WorkspaceDataError(f"invalid JSON in {target} at line {line_number}: {exc.msg}") from exc
            if not isinstance(record, dict):
                raise WorkspaceDataError(f"record in {target} at line {line_number} must be an object")
            records.append(record)
        return records

    def append_json(self, path: str | Path, record: Mapping[str, Any]) -> None:
        """Append one whole JSON line and force it to storage before returning."""
        target = self._target(path)
        encoded = (json.dumps(dict(record), ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode(
            "utf-8"
        )
        descriptor = os.open(target, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
        try:
            written = os.write(descriptor, encoded)
            if written != len(encoded):
                raise OSError(f"short write while appending {target}")
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def atomic_write_json(self, path: str | Path, data: Mapping[str, Any]) -> None:
        text = json.dumps(dict(data), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        self.atomic_write_text(path, text)

    def atomic_write_text(self, path: str | Path, text: str) -> None:
        """Replace a private file atomically and durably."""
        target = self._target(path)
        descriptor, temporary_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, target)
            self._fsync_directory(target.parent)
        finally:
            temporary.unlink(missing_ok=True)

    def _target(self, path: str | Path) -> Path:
        given = Path(path)
        candidate = given if given.is_absolute() else self.path / given
        resolved = candidate.resolve(strict=False)
        try:
            resolved.relative_to(self.path)
        except ValueError as exc:
            raise WorkspaceContractError(f"workspace path escapes {self.path}: {given}") from exc
        return resolved

    @staticmethod
    def _fsync_directory(directory: Path) -> None:
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        try:
            descriptor = os.open(directory, flags)
        except OSError:
            return
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


@dataclass
class Incident:
    """One incident this agent believes in, as it has described it so far."""

    id: str
    alert_ids: list[str] = field(default_factory=list)
    status: str = "open"
    diagnosed: bool = False
    rca: dict[str, object] | None = None
    """The last root-cause claim the guard accepted for it: services, category, artifact, committed."""
    verification: list[dict[str, object]] = field(default_factory=list)
    """Recent read observations during investigation or after repair, not an automatic recovery verdict."""
    repair_attempt: dict[str, object] | None = None
    """The latest repair's turn, tool, arguments, result and error, when recorded by the driver."""


@dataclass
class Checkpoint:
    """The agent's state at the end of a turn, and its state at the start of the next one."""

    turn: int = 0
    incidents: dict[str, Incident] = field(default_factory=dict)
    mapping_published_turn: int | None = None
    tokens_used: int = 0
    notes: list[str] = field(default_factory=list)

    def incident_for(self, alert_ids: list[str]) -> Incident | None:
        """The incident these alerts belong to: an open one if there is one, else a new one."""
        new = sorted(set(alert_ids) - self.assigned_alert_ids())
        if not new:
            return None
        for incident in self.incidents.values():
            if incident.status != "resolved":
                incident.alert_ids = sorted(set(incident.alert_ids) | set(new))
                return incident
        incident = Incident(id=f"inc-{len(self.incidents) + 1}", alert_ids=new)
        self.incidents[incident.id] = incident
        return incident

    def assigned_alert_ids(self) -> set[str]:
        """Every alert some incident already holds."""
        return {alert_id for incident in self.incidents.values() for alert_id in incident.alert_ids}

    @property
    def open_incidents(self) -> list[Incident]:
        return [incident for incident in self.incidents.values() if incident.status != "resolved"]


def workspace_path() -> Path:
    """Where this agent may write."""
    return WorkspaceRoot.from_environment().path


def load() -> Checkpoint:
    """The last turn's checkpoint, or an empty one on the first turn or after a corrupt write."""
    workspace = WorkspaceRoot.from_environment()
    path = workspace.file(CHECKPOINT)
    if not path.exists():
        return Checkpoint()
    try:
        raw = workspace.read_json(path)
    except WorkspaceDataError as exc:
        # A turn killed mid-write leaves a truncated file.
        logger.warning("the checkpoint could not be read, starting fresh: %s", exc)
        return Checkpoint()
    incidents = {key: Incident(**value) for key, value in raw.pop("incidents", {}).items()}
    return Checkpoint(incidents=incidents, **raw)


def save(checkpoint: Checkpoint) -> None:
    """Write the checkpoint, atomically, so a kill mid-write cannot leave half of one."""
    workspace = WorkspaceRoot.from_environment()
    workspace.atomic_write_json(CHECKPOINT, asdict(checkpoint))
