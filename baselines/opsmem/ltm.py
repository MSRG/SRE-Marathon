"""OpsMem's long-term memory: patterns, the procedures and cases they point at, and how it changes."""

import csv
import hashlib
import io
import json
import uuid
from collections.abc import Iterable
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from baselines.common.workspace import WorkspaceRoot
from baselines.opsmem.errors import InvalidMemory

PATTERNS, PROCEDURES, CASES = "patterns.jsonl", "procedures.jsonl", "cases.jsonl"
PROCEDURE_EDGES, CASE_EDGES = "pattern_procedure_edges.csv", "pattern_case_edges.csv"
FILES = (PATTERNS, PROCEDURES, CASES, PROCEDURE_EDGES, CASE_EDGES)

_ID_NAMESPACE = uuid.UUID("6f1d3c0a-0091-4a0b-9c5e-0b5d5e0a0091")


@dataclass(frozen=True)
class Pattern:
    """The core entry: the signals that recognise a failure, and the root cause they point to."""

    pattern_id: str
    signals: tuple[str, ...]
    root_cause: str
    content: str = ""


@dataclass(frozen=True)
class Procedure:
    procedure_id: str
    symptoms: tuple[str, ...]
    content: str = ""


@dataclass(frozen=True)
class Case:
    case_id: str
    symptoms: tuple[str, ...]
    root_cause: str
    content: str = ""


@dataclass(frozen=True)
class Link:
    """A weighted edge from a pattern to one procedure or one case."""

    pattern_id: str
    target_id: str
    weight: float


@dataclass(frozen=True)
class Change:
    """One edit to the store."""

    knowledge_type: str
    action: str
    target_id: str | None = None
    object: dict | None = None


_KINDS = {
    "pattern": ("patterns", "pattern_id", Pattern),
    "procedure": ("procedures", "procedure_id", Procedure),
    "case": ("cases", "case_id", Case),
}
_EDGE_KINDS = {"pattern_procedure": "procedure_links", "pattern_case": "case_links"}


@dataclass(frozen=True)
class LongTermMemory:
    patterns: tuple[Pattern, ...] = ()
    procedures: tuple[Procedure, ...] = ()
    cases: tuple[Case, ...] = ()
    procedure_links: tuple[Link, ...] = ()
    case_links: tuple[Link, ...] = ()

    @classmethod
    def load(cls, directory: Path) -> "LongTermMemory":
        """Read and validate the five files."""
        try:
            memory = cls(
                patterns=tuple(_entry(Pattern, row) for row in _json_lines(directory / PATTERNS)),
                procedures=tuple(_entry(Procedure, row) for row in _json_lines(directory / PROCEDURES)),
                cases=tuple(_entry(Case, row) for row in _json_lines(directory / CASES)),
                procedure_links=_links(directory / PROCEDURE_EDGES, "procedure_id"),
                case_links=_links(directory / CASE_EDGES, "case_id"),
            )
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise InvalidMemory(f"the long-term memory in {directory} cannot be read: {exc}") from exc
        memory.validate()
        return memory

    def validate(self) -> None:
        """Upstream's store rules: UUID ids, unique per kind, signals on every pattern, no dangling edge."""
        for bucket, id_field, _record in _KINDS.values():
            seen: set[str] = set()
            for entry in getattr(self, bucket):
                entry_id = getattr(entry, id_field)
                if not is_uuid(entry_id):
                    raise InvalidMemory(f"{id_field} is not a UUID: {entry_id}")
                if entry_id in seen:
                    raise InvalidMemory(f"duplicate {id_field}: {entry_id}")
                seen.add(entry_id)
        for pattern in self.patterns:
            if not pattern.signals:
                raise InvalidMemory(f"pattern {pattern.pattern_id} has no signals")
        pattern_ids = {pattern.pattern_id for pattern in self.patterns}
        for links, targets in (
            (self.procedure_links, {procedure.procedure_id for procedure in self.procedures}),
            (self.case_links, {case.case_id for case in self.cases}),
        ):
            for link in links:
                if link.pattern_id not in pattern_ids or link.target_id not in targets:
                    raise InvalidMemory(f"dangling edge: {link.pattern_id} -> {link.target_id}")

    def apply(self, changes: Iterable[Change]) -> "LongTermMemory":
        """The store after `changes`, validated."""
        changes = list(changes)
        memory = self
        for change in changes:
            if change.action == "delete":
                memory = memory._delete(change)
        renamed: dict[str, str] = {}
        for change in changes:
            if change.action == "create" and change.knowledge_type != "relation":
                memory = memory._create(change, renamed)
        for change in changes:
            if change.action == "create" and change.knowledge_type == "relation":
                memory = memory._link(change, renamed)
        unknown = [change.action for change in changes if change.action not in ("create", "delete")]
        if unknown:
            raise InvalidMemory(f"unsupported action: {unknown[0]}")
        memory.validate()
        return memory

    def _delete(self, change: Change) -> "LongTermMemory":
        if change.knowledge_type not in _KINDS or not change.target_id:
            raise InvalidMemory(f"a delete needs a node kind and a target_id, got {change}")
        bucket, id_field, _record = _KINDS[change.knowledge_type]
        kept = tuple(entry for entry in getattr(self, bucket) if getattr(entry, id_field) != change.target_id)
        if len(kept) == len(getattr(self, bucket)):
            raise InvalidMemory(f"delete of a missing {change.knowledge_type}: {change.target_id}")
        target = change.target_id
        procedure_links, case_links = self.procedure_links, self.case_links
        if change.knowledge_type == "pattern":
            procedure_links = tuple(link for link in procedure_links if link.pattern_id != target)
            case_links = tuple(link for link in case_links if link.pattern_id != target)
        elif change.knowledge_type == "procedure":
            procedure_links = tuple(link for link in procedure_links if link.target_id != target)
        else:
            case_links = tuple(link for link in case_links if link.target_id != target)
        return replace(self, **{bucket: kept}, procedure_links=procedure_links, case_links=case_links)

    def _create(self, change: Change, renamed: dict[str, str]) -> "LongTermMemory":
        if change.knowledge_type not in _KINDS or not isinstance(change.object, dict):
            raise InvalidMemory(f"a create needs a node kind and an object, got {change}")
        bucket, id_field, record = _KINDS[change.knowledge_type]
        given = str(change.object.get(id_field) or "").strip()
        try:
            entry = _entry(record, {**change.object, id_field: given or "pending"})
        except (KeyError, TypeError, ValueError) as exc:
            raise InvalidMemory(f"a {change.knowledge_type} cannot be made from {change.object}: {exc}") from exc
        if not is_uuid(given):
            entry = replace(entry, **{id_field: content_id(change.knowledge_type, entry)})
            if given:
                renamed[given] = getattr(entry, id_field)
        return replace(self, **{bucket: (*getattr(self, bucket), entry)})

    def _link(self, change: Change, renamed: dict[str, str]) -> "LongTermMemory":
        relation = change.object or {}
        try:
            bucket = _EDGE_KINDS[relation["edge_type"]]
            source, target = str(relation["source_id"]), str(relation["target_id"])
            link = Link(renamed.get(source, source), renamed.get(target, target), float(relation["weight"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise InvalidMemory(f"a relation cannot be made from {relation}: {exc}") from exc
        held = getattr(self, bucket)
        if any((one.pattern_id, one.target_id) == (link.pattern_id, link.target_id) for one in held):
            return self
        return replace(self, **{bucket: (*held, link)})

    def save(self, directory: Path) -> None:
        """Write the five files, each atomically."""
        root = WorkspaceRoot(directory)
        for name, text in self._rendered().items():
            root.atomic_write_text(name, text)

    def digest(self) -> str:
        """A content address for the whole store."""
        material = "\0".join(f"{name}\n{text}" for name, text in self._rendered().items())
        return hashlib.sha256(material.encode()).hexdigest()

    def _rendered(self) -> dict[str, str]:
        return {
            PATTERNS: _render_lines(self.patterns),
            PROCEDURES: _render_lines(self.procedures),
            CASES: _render_lines(self.cases),
            PROCEDURE_EDGES: _render_links(self.procedure_links, "procedure_id"),
            CASE_EDGES: _render_links(self.case_links, "case_id"),
        }


def content_id(knowledge_type: str, entry: Pattern | Procedure | Case) -> str:
    """The UUID an entry is stored under when it arrives without one: a function of what it says."""
    _bucket, id_field, _record = _KINDS[knowledge_type]
    content = json.dumps({**asdict(entry), id_field: ""}, sort_keys=True, ensure_ascii=False)
    return str(uuid.uuid5(_ID_NAMESPACE, f"{knowledge_type}:{content}"))


def is_uuid(value: object) -> bool:
    try:
        uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return False
    return True


def _strings(value: object) -> tuple[str, ...]:
    items = value if isinstance(value, list | tuple) else [] if value is None else [value]
    return tuple(str(item).strip() for item in items if str(item).strip())


def _entry(record: type, row: dict):
    """One store entry from a JSON row."""
    if record is Pattern:
        return Pattern(str(row["pattern_id"]), _strings(row.get("signals")), str(row["root_cause"]).strip(), _text(row))
    if record is Procedure:
        return Procedure(str(row["procedure_id"]), _strings(row.get("symptoms")), _text(row))
    return Case(str(row["case_id"]), _strings(row.get("symptoms")), str(row["root_cause"]).strip(), _text(row))


def _text(row: dict) -> str:
    return str(row.get("content") or "").strip()


def _json_lines(path: Path) -> list[dict]:
    """One JSON object per line, split on the newline alone."""
    return [json.loads(line) for line in path.read_text(encoding="utf-8").split("\n") if line.strip()]


def _links(path: Path, target_field: str) -> tuple[Link, ...]:
    with path.open(encoding="utf-8", newline="") as handle:
        return tuple(Link(row["pattern_id"], row[target_field], float(row["weight"])) for row in csv.DictReader(handle))


def _render_lines(entries: tuple) -> str:
    return "".join(json.dumps(asdict(entry), ensure_ascii=False) + "\n" for entry in entries)


def _render_links(links: tuple[Link, ...], target_field: str) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["pattern_id", target_field, "weight"])
    writer.writerows([link.pattern_id, link.target_id, repr(link.weight)] for link in links)
    return buffer.getvalue()
