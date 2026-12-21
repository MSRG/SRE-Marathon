"""Durable ORBIT memory and append-only charter primitives."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from baselines.common.workspace import WorkspaceRoot
from baselines.orbit.schemas import JsonObject

MAX_LESSONS_PER_WAKE = 3
MAX_CHARTER_TOKENS = 2_000


class MemoryMode(StrEnum):
    OFF = "off"
    READ_ONLY = "read-only"
    EPISODIC = "episodic"
    FULL = "full"


@dataclass(frozen=True)
class Lesson:
    text: str
    utility: float
    validated: bool
    evidence: str

    def __post_init__(self) -> None:
        if not self.text.strip():
            raise ValueError("lesson text must not be empty")
        if self.utility < 0:
            raise ValueError("lesson utility must not be negative")
        if not self.evidence.strip():
            raise ValueError("lesson evidence must not be empty")


class LearningStore:
    """Three memory stores plus an append-only, utility-ranked charter log."""

    def __init__(
        self,
        root: str | Path | WorkspaceRoot,
        *,
        mode: MemoryMode = MemoryMode.FULL,
        frozen_charter: bool = False,
    ):
        workspace = root if isinstance(root, WorkspaceRoot) else WorkspaceRoot(root)
        self.storage = workspace.directory("memory", create=True)
        self.root = self.storage.path
        self.mode = MemoryMode(mode)
        self.frozen_charter = frozen_charter
        self.episodic_path = self.storage.file("episodic.jsonl")
        self.procedural_path = self.storage.file("procedural.jsonl")
        self.detection_path = self.storage.file("detection.jsonl")
        self.charter_path = self.storage.file("charter.jsonl")
        self._lessons_this_wake = 0
        for path in (self.episodic_path, self.procedural_path, self.detection_path, self.charter_path):
            self.storage.touch(path)

    @property
    def writable(self) -> bool:
        return self.mode not in {MemoryMode.OFF, MemoryMode.READ_ONLY}

    def reset_wake(self) -> None:
        self._lessons_this_wake = 0

    def context(self) -> JsonObject:
        if self.mode == MemoryMode.OFF:
            return {"mode": self.mode.value, "charter": [], "episodic": [], "procedural": [], "detection": []}
        return {
            "mode": self.mode.value,
            "charter": self.active_charter(),
            "episodic": self._read(self.episodic_path)[-20:],
            "procedural": self._read(self.procedural_path)[-20:] if self.mode == MemoryMode.FULL else [],
            "detection": self._read(self.detection_path)[-20:] if self.mode == MemoryMode.FULL else [],
        }

    def record_episode(self, record: JsonObject) -> bool:
        if not self.writable:
            return False
        self._append(self.episodic_path, record)
        return True

    def promote_recipe(self, record: JsonObject) -> bool:
        if self.mode != MemoryMode.FULL or not bool(record.get("validated")):
            return False
        recipe_id = record.get("recipe_id")
        if recipe_id is not None and any(
            entry.get("recipe_id") == recipe_id for entry in self._read(self.procedural_path)
        ):
            return False
        self._append(self.procedural_path, record)
        return True

    def record_detection(self, record: JsonObject) -> bool:
        if self.mode != MemoryMode.FULL or not bool(record.get("validated")):
            return False
        self._append(self.detection_path, record)
        return True

    def append_lesson(self, lesson: Lesson) -> bool:
        if not self.writable or self.frozen_charter or not lesson.validated:
            return False
        if self._lessons_this_wake >= MAX_LESSONS_PER_WAKE:
            return False
        self._append(
            self.charter_path,
            {
                "text": lesson.text.strip(),
                "utility": lesson.utility,
                "validated": True,
                "evidence": lesson.evidence,
            },
        )
        self._lessons_this_wake += 1
        return True

    def active_charter(self) -> list[JsonObject]:
        """Select highest-utility validated lessons without rewriting the append-only log."""
        lessons = [entry for entry in self._read(self.charter_path) if entry.get("validated")]
        lessons.sort(key=lambda item: (float(item.get("utility", 0.0)), str(item.get("ts", ""))), reverse=True)
        selected: list[JsonObject] = []
        tokens = 0
        for lesson in lessons:
            estimate = max(1, len(str(lesson.get("text", ""))) // 4)
            if tokens + estimate > MAX_CHARTER_TOKENS:
                continue
            selected.append(lesson)
            tokens += estimate
        return selected

    def reflex_recipe(self, *, service: str | None, fault_family: str | None) -> JsonObject | None:
        if self.mode != MemoryMode.FULL:
            return None
        candidates = [entry for entry in self._read(self.procedural_path) if entry.get("validated")]
        for recipe in reversed(candidates):
            if service and recipe.get("service") not in {None, service}:
                continue
            if fault_family and recipe.get("fault_family") not in {None, fault_family}:
                continue
            action = recipe.get("action")
            if isinstance(action, dict):
                return dict(action)
        return None

    def wipe(self) -> None:
        """The memory-wipe ablation; the fixed charter v0 lives in code and is unaffected."""
        for path in (self.episodic_path, self.procedural_path, self.detection_path, self.charter_path):
            self.storage.atomic_write_text(path, "")

    def _read(self, path: Path) -> list[JsonObject]:
        return self.storage.read_json_lines(path)

    def _append(self, path: Path, record: JsonObject) -> None:
        payload = {
            "ts": datetime.now(UTC).isoformat(),
            **record,
        }
        self.storage.append_json(path, payload)
