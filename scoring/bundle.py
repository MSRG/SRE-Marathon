"""Loading a sealed run bundle.

Order matters: the manifest is read first so the schema version can be refused before anything
else is parsed, then the seal is verified, then the records. A bundle that fails any of these is
not scored — a partially understood bundle still produces numbers, and those numbers are the
dangerous kind.

Every text read here names UTF-8 explicitly. Left to the default, the platform's locale decides
how the bytes become characters, and the same sealed bundle would then score differently on two
hosts.
"""

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

from pydantic import TypeAdapter, ValidationError

from scoring import SUPPORTED_BUNDLE_SCHEMAS
from scoring.errors import BundleError, SchemaVersionError, SealError
from scoring.openmetrics import Series, parse_series
from scoring.records import (
    Alert,
    AuditRecord,
    Claim,
    Event,
    LedgerEntry,
    LlmCall,
    Manifest,
    MappingClaim,
    Probe,
    RcaClaim,
    Record,
    Snapshot,
    StatusClaim,
)

MANIFEST_NAME = "manifest.json"
SERIES_DIR = "series"
SNAPSHOTS_DIR = "snapshots"
_JSONL_FILES = ("ledger.jsonl", "alerts.jsonl", "probes.jsonl", "events.jsonl", "audit.jsonl", "llm.jsonl")
_SUBDIRECTORIES = ((SERIES_DIR, "*.om"), (SNAPSHOTS_DIR, "*.json"))


@dataclass(frozen=True)
class Bundle:
    """One sealed run, parsed. Every collection is in the order the recorder wrote it."""

    path: Path
    manifest: Manifest
    ledger: tuple[LedgerEntry, ...]
    alerts: tuple[Alert, ...]
    probes: tuple[Probe, ...]
    events: tuple[Event, ...]
    audit: tuple[AuditRecord, ...]
    llm: tuple[LlmCall, ...]
    claims: tuple[MappingClaim | RcaClaim | StatusClaim, ...]
    snapshots: tuple[Snapshot, ...]
    series: tuple[Series, ...] = field(default=())

    @property
    def mapping_claims(self) -> tuple[MappingClaim, ...]:
        return tuple(c for c in self.claims if isinstance(c, MappingClaim))

    @property
    def rca_claims(self) -> tuple[RcaClaim, ...]:
        return tuple(c for c in self.claims if isinstance(c, RcaClaim))


def load_bundle(path: str | Path, *, verify_seal: bool = True) -> Bundle:
    """Parse a sealed bundle directory.

    Set ``verify_seal=False`` only for a bundle you are in the middle of authoring; a scored run
    always verifies.
    """
    root = Path(path)
    if not root.is_dir():
        raise BundleError(f"{root}: not a bundle directory")

    manifest = _load_manifest(root)
    if verify_seal:
        if manifest.sealed is not True:
            raise SealError(f"{root}: bundle is not sealed; a public score requires manifest.sealed true")
        _verify_seal(root, manifest)

    return Bundle(
        path=root,
        manifest=manifest,
        ledger=_load_jsonl(root / "ledger.jsonl", LedgerEntry),
        alerts=_load_jsonl(root / "alerts.jsonl", Alert),
        probes=_load_jsonl(root / "probes.jsonl", Probe),
        events=_load_jsonl(root / "events.jsonl", Event),
        audit=_load_jsonl(root / "audit.jsonl", AuditRecord),
        llm=_load_jsonl(root / "llm.jsonl", LlmCall),
        claims=_load_jsonl(root / "claims.jsonl", TypeAdapter(Claim)),
        snapshots=_load_snapshots(root / SNAPSHOTS_DIR),
        series=_load_series(root / SERIES_DIR),
    )


def _load_manifest(root: Path) -> Manifest:
    path = root / MANIFEST_NAME
    if not path.is_file():
        raise BundleError(f"{path}: missing manifest")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise BundleError(f"{path}: invalid JSON: {exc}") from exc

    # Read the declared version before validating the rest: an unknown schema may legitimately
    # carry fields this scorer would otherwise reject one-by-one with a confusing message.
    declared = (payload.get("versions") or {}).get("bundle_schema")
    if declared not in SUPPORTED_BUNDLE_SCHEMAS:
        raise SchemaVersionError(
            f"{path}: bundle schema {declared!r} is not supported by this scorer "
            f"(supported: {sorted(SUPPORTED_BUNDLE_SCHEMAS)})"
        )
    try:
        return Manifest.model_validate(payload)
    except ValidationError as exc:
        raise BundleError(f"{path}: {exc}") from exc


def _verify_seal(root: Path, manifest: Manifest) -> None:
    """Check the seal in both directions.

    Checking only that every sealed file is intact leaves the other half open: a file the seal
    does not name is still read, parsed, and scored, and the bundle reports as intact while it
    happens. So the files on disk are checked against the seal as well.
    """
    if not manifest.seal:
        raise SealError(f"{root}: manifest carries no seal")
    for relative, expected in sorted(manifest.seal.items()):
        target = _confined(root, relative)
        if not target.is_file():
            raise SealError(f"{root}: sealed file is missing: {relative}")
        actual = hashlib.sha256(target.read_bytes()).hexdigest()
        if actual != expected:
            raise SealError(f"{root}: seal mismatch for {relative}: expected {expected}, found {actual}")
    unsealed = sorted(_read_paths(root) - set(manifest.seal))
    if unsealed:
        raise SealError(f"{root}: the seal does not name a file the scorer reads: {', '.join(unsealed)}")


def _confined(root: Path, relative: str) -> Path:
    """The file a seal entry names, or a refusal when the entry leaves the bundle.

    ``..%2f`` is ``../`` once decoded. An absolute path joins away from ``root`` on its own.
    Both are rejected before any byte is read.
    """
    decoded = relative
    for _ in range(4):
        nxt = unquote(decoded)
        if nxt == decoded:
            break
        decoded = nxt
    decoded = decoded.replace("\\", "/")
    path = Path(decoded)
    if not decoded or decoded.startswith("/") or path.is_absolute() or ".." in path.parts:
        raise SealError(f"{root}: seal path escapes the bundle: {relative}")
    target = (root.resolve() / path).resolve()
    if not target.is_relative_to(root.resolve()):
        raise SealError(f"{root}: seal path escapes the bundle: {relative}")
    return target


def _load_jsonl[T](path: Path, model: type[T] | TypeAdapter[T]) -> tuple[T, ...]:
    """Parse one JSONL file, enforcing the append-only timestamp ordering invariant.

    ``model`` is a record type, or a ``TypeAdapter`` for the claim union, which has no single type.
    """
    if not path.is_file():
        return ()
    adapter = model if isinstance(model, TypeAdapter) else TypeAdapter(model)
    records: list[T] = []
    previous: float | None = None
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        record = _parse_line(path, lineno, line, adapter)
        ts = _timestamp_of(record)
        if previous is not None and ts < previous:
            raise BundleError(
                f"{path}:{lineno}: records must not go backwards in time ({ts} after {previous}); "
                "a sealed bundle is append-only"
            )
        previous = ts
        records.append(record)
    return tuple(records)


def _parse_line[T](path: Path, lineno: int, line: str, adapter: TypeAdapter[T]) -> T:
    try:
        payload = json.loads(line)
    except json.JSONDecodeError as exc:
        raise BundleError(f"{path}:{lineno}: invalid JSON: {exc}") from exc
    try:
        return adapter.validate_python(payload)
    except ValidationError as exc:
        raise BundleError(f"{path}:{lineno}: {exc}") from exc


def _timestamp_of(record: Record) -> float:
    for attribute in ("ts_s", "fired_at_s", "t0_s"):
        value = getattr(record, attribute, None)
        if value is not None:
            return float(value)
    raise BundleError(f"{type(record).__name__}: no timestamp field to order by")


def _load_snapshots(directory: Path) -> tuple[Snapshot, ...]:
    if not directory.is_dir():
        return ()
    snapshots = []
    for path in sorted(directory.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise BundleError(f"{path}: invalid JSON: {exc}") from exc
        try:
            snapshots.append(Snapshot.model_validate(payload))
        except ValidationError as exc:
            raise BundleError(f"{path}: {exc}") from exc
    return tuple(sorted(snapshots, key=lambda s: (s.ts_s, s.snapshot_id)))


def _load_series(directory: Path) -> tuple[Series, ...]:
    """Parse every series file, refusing two series that share one identity.

    A metric name plus its full label set identifies one series. Two files claiming the same
    identity is a malformed bundle rather than a metric question: whichever consumer groups
    series by identity would keep one of them and drop the other, so degradation
    impact) would integrate half the evidence and report a number that looks ordinary.
    """
    if not directory.is_dir():
        return ()
    loaded: list[Series] = []
    source_of: dict[tuple[str, tuple[tuple[str, str], ...]], Path] = {}
    for path in sorted(directory.glob("*.om")):
        for series in parse_series(path.read_text(encoding="utf-8"), source=str(path)):
            identity = (series.name, series.labels)
            if identity in source_of:
                raise BundleError(f"{path}: series {_identity(series)} is already defined in {source_of[identity]}")
            source_of[identity] = path
            loaded.append(series)
    return tuple(loaded)


def _identity(series: Series) -> str:
    """``name{label="value",...}`` — what makes two series the same series."""
    labels = ",".join(f'{key}="{value}"' for key, value in series.labels)
    return f"{series.name}{{{labels}}}"


def _read_paths(root: Path) -> set[str]:
    """Every bundle-relative path the loader reads, and so every path the seal must name.

    ``manifest.json`` is deliberately outside this set: it carries the seal, so it cannot be
    inside it.
    """
    paths = {name for name in _JSONL_FILES + ("claims.jsonl",) if (root / name).is_file()}
    for subdirectory, pattern in _SUBDIRECTORIES:
        paths.update(f"{subdirectory}/{path.name}" for path in (root / subdirectory).glob(pattern))
    return paths


def seal_for(root: Path) -> dict[str, str]:
    """The seal a bundle at ``root`` should carry: sha256 per bundle-relative file, manifest aside."""
    return {
        relative: hashlib.sha256((root / relative).read_bytes()).hexdigest() for relative in sorted(_read_paths(root))
    }
