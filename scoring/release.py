"""Loading a benchmark release: the scoring truth the bundle deliberately does not carry.

Artifact predicates, the objective spec, the shared-infrastructure allowlist, the alias table, the
route table, and the user-impact reference table all belong to a release, not to a run. Keeping them
separate lets a rule-pack fix be re-scored rather than re-recorded.

A release written by ``harness/certify.py`` also carries each problem's measured alert signature. The
scorer parses it and does not read it: an alert reaches a problem through the ledger's own cone,
window and namespace, so the pipeline's releases are rendered offline and carry none.

Reads here name UTF-8 explicitly, for the reason ``bundle.py`` gives: the default is whatever the
host's locale says, and a scorer whose answer depends on the host is not a pure function.
"""

import hashlib
import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from scoring.errors import ReleaseError

RELEASE_FILE = "release.json"
PROBLEMS_DIR = "problems"
REFS_FILE = "refs.json"
ALIASES_FILE = "aliases.json"
ROUTES_FILE = "routes.json"
RULES_FILE = "rules.json"


def collapse_whitespace(text: str) -> str:
    """Collapse runs of whitespace, and change nothing else."""
    return " ".join(text.split())


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AliasTable(_Model):
    """Human-ratified equivalences the scorer's localization comparison honors.

    Each pair is unordered and treated as equal. Frozen with the release, the same as its
    signatures; a release with no ``aliases.json`` has an empty table, so no archived score moves.
    Artifact pairs are matched with whitespace collapsed, as the exact comparison is;
    category pairs are matched exactly, as the category comparison is.
    """

    artifact_aliases: tuple[tuple[str, str], ...] = ()
    category_aliases: tuple[tuple[str, str], ...] = ()

    def artifact_equal(self, left: str, right: str) -> bool:
        """Do two artifact references name the same thing?

        Whitespace-collapsed equality first, then the ratified pairs. Case
        is not folded and separators are not rewritten: ``pool_size`` and ``Pool_Size`` are
        different config keys, and a Go identifier's case is meaningful.
        """
        left, right = collapse_whitespace(left), collapse_whitespace(right)
        if left == right:
            return True
        want = frozenset({left, right})
        return any(
            frozenset({collapse_whitespace(a), collapse_whitespace(b)}) == want for a, b in self.artifact_aliases
        )

    def category_equal(self, left: str, right: str) -> bool:
        """Do two category names mean the same thing? Exact, then the ratified pairs."""
        if left == right:
            return True
        want = frozenset({left, right})
        return any(frozenset({a, b}) == want for a, b in self.category_aliases)

    def sha256(self) -> str:
        """The fifth version axis: what this table says, hashed.

        Taken over a canonical serialization of the loaded pairs rather than over the file's bytes,
        so a release with no ``aliases.json`` has the empty table's hash rather than no value, and
        reformatting the file without changing what it says does not move the axis.
        """
        canonical = json.dumps(
            {
                "artifact_aliases": [list(pair) for pair in self.artifact_aliases],
                "category_aliases": [list(pair) for pair in self.category_aliases],
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class AlertSignature(_Model):
    """What certification observed when a problem was injected alone.

    Written by ``harness/certify.py``, which the current pipeline does not use and which is kept for
    future use. The scorer parses this so a certified release loads, and does not read it.
    ``claims_everything`` is certification's coverage test.
    """

    rule_ids: tuple[str, ...]
    label_shape: dict[str, str] = Field(default_factory=dict)
    """Labels an alert of any of this signature's rules must carry.

    Older certified releases may carry only this field and leave ``rule_label_shapes`` empty."""
    rule_label_shapes: dict[str, dict[str, str]] = Field(default_factory=dict)
    """Per rule, the labels an alert of *that* rule must carry.

    One shape per rule is what keeps a signature discriminative when a fault fires alerts from two
    metric sources that spell the namespace differently, and what preserves ``target`` on the rules
    that provide it."""
    window_start_s: float
    window_end_s: float

    def labels_for(self, rule_id: str) -> dict[str, str]:
        """Every label constraint this signature puts on one rule, both fields combined."""
        return {**self.label_shape, **self.rule_label_shapes.get(rule_id, {})}

    def claims_everything(self, other: "AlertSignature") -> bool:
        """Would this signature claim every alert ``other`` can claim?

        Containment, not equality, is what makes two problems inseparable: a wider rule set and a
        smaller label shape are both *more* permissive, so a signature can subsume another without
        equalling it, and every alert the subsumed one claims is then ambiguous. The window is
        excluded because it is fragile under overlap.

        An empty signature claims nothing, so it neither contains nor is contained.
        """
        if not self.rule_ids or not other.rule_ids:
            return False
        if not set(other.rule_ids) <= set(self.rule_ids):
            return False
        return all(self.labels_for(rule).items() <= other.labels_for(rule).items() for rule in other.rule_ids)


class ConfigAssertion(_Model):
    """A declarative artifact predicate for a config-category problem."""

    configmap: str
    key: str
    expected_value: str | None = None
    expected_sha256: str | None = None
    forbidden_value: str | None = None
    """The buggy value. Present so a snapshot that still carries it fails fast and legibly."""


class ArtifactPredicate(_Model):
    """How to decide whether the culprit artifact was actually corrected.

    ``kind='config'`` is checked against the snapshot's config state, ``kind='code'`` against the
    golden fix hunks, and ``kind='chaos_cleared'`` needs no check: the fault orchestrator knows the
    chaos spec is gone. ``grading_test_ref`` is recorded by some releases and read by nothing.
    """

    kind: str
    config_assertions: tuple[ConfigAssertion, ...] = ()
    golden_hunks: tuple[str, ...] = ()
    baseline_image_digests: dict[str, str] = Field(default_factory=dict)
    """Digest each workload had before this fault, keyed ``namespace/service``.

    Empty when the release has not pinned one.
    """
    grading_test_ref: str | None = None


class ProblemCertification(_Model):
    """What a release says about one problem. The scorer reads only ``artifact``."""

    problem_id: str
    signature: AlertSignature = AlertSignature(rule_ids=(), window_start_s=0.0, window_end_s=0.0)
    """The measured signature of a certified release, or empty for a rendered one. Not read by the
    scorer."""
    artifact: ArtifactPredicate
    coverage: str = "distinctive"
    """The coverage state a certified release records: ``distinctive``, ``declared_silent``, or
    ``shared_signature``. A rendered release carries none and reads as ``distinctive``."""
    shares_signature_with: tuple[str, ...] = ()
    """For a ``shared_signature`` problem, the siblings its signature is inseparable from."""


class ServiceObjective(_Model):
    """The frozen service-level objective one service's badness is measured against."""

    service: str
    latency_threshold_ms: float | None = None


class Release(_Model):
    """One benchmark release, as the scorer consumes it."""

    release_id: str
    rule_pack: str
    library: str
    app: str
    scrape_interval_s: float = 5.0
    mutating_budget_per_tick: int = 30
    shared_allowlist: tuple[str, ...] = ()
    """The services any action may touch regardless of cone."""
    forbidden_operations: tuple[str, ...] = ()
    objectives: tuple[ServiceObjective, ...] = ()
    problems: dict[str, ProblemCertification] = Field(default_factory=dict)
    reference_uim: dict[str, dict[str, float]] = Field(default_factory=dict)
    """seed (as a string) -> {'null': UIM_null, 'oracle': UIM_oracle, 'offered_requests': count}.

    ``offered_requests`` is the no-action run's integrated request rate.
    """
    aliases: AliasTable = Field(default_factory=AliasTable)
    """Ratified artifact/category equivalences localization honors. Empty by default."""
    rule_ids: tuple[str, ...] = ()
    """The alert rule names the release's pack defines, from ``rules.json``.

    A rendered release carries no signatures, so this is what the preflight compares against the
    rules Prometheus has loaded. Empty for a release rendered or certified before the file existed;
    a certified release constrains the pack through its signatures instead.
    """
    release_sha256: str = ""
    """Hash of the release files on disk. Set by ``load_release``; empty for an in-memory release."""
    alert_rule_ids: tuple[str, ...] = ()
    """Rule names this release was rendered with. Empty on a release written before the field."""
    alert_rules_sha256: str = ""
    """sha256 of the ``rules.json`` bytes this release was rendered with."""
    routes: dict[str, str] = Field(default_factory=dict)
    """Request path -> the service that serves it, from the release's optional ``routes.json``.

    The ``target`` and ``http_route`` labels hold a path such as ``/api/products``, which names a
    route and not a workload, so this is the only way such an alert reaches an entity.
    A release without the file resolves no route alerts, and they fall back to matching every
    occurrence open in their namespace.
    """

    def certification(self, problem_id: str) -> ProblemCertification | None:
        return self.problems.get(problem_id)

    def references_for(self, seed: int) -> tuple[float, float] | None:
        """(UIM_null, UIM_oracle) for ``seed``, or None when a reference is unavailable."""
        entry = self.reference_uim.get(str(seed))
        if not entry or "null" not in entry or "oracle" not in entry:
            return None
        return entry["null"], entry["oracle"]

    def offered_requests_for(self, seed: int) -> float | None:
        """Requests the no-action run offered, or None when this seed's reference omits the count."""
        entry = self.reference_uim.get(str(seed)) or {}
        value = entry.get("offered_requests")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value)


def load_release(path: str | Path, *, expected_id: str | None = None) -> Release:
    """Parse a release directory.

    ``expected_id`` is the manifest's pin. A mismatch is refused, because scoring a run against a
    release it was not recorded under silently changes what its numbers mean.
    """
    root = Path(path)
    if not root.is_dir():
        raise ReleaseError(f"{root}: not a release directory")

    payload = _read_json(root / RELEASE_FILE)
    payload["problems"] = _load_problems(root / PROBLEMS_DIR)
    refs_path = root / REFS_FILE
    if refs_path.is_file():
        payload["reference_uim"] = _read_json(refs_path)
    aliases_path = root / ALIASES_FILE
    if aliases_path.is_file():
        payload["aliases"] = _read_json(aliases_path)
    routes_path = root / ROUTES_FILE
    if routes_path.is_file():
        payload["routes"] = _read_json(routes_path)
    rules_path = root / RULES_FILE
    if rules_path.is_file():
        payload["rule_ids"] = _read_json(rules_path)

    try:
        release = Release.model_validate(payload)
    except ValidationError as exc:
        raise ReleaseError(f"{root / RELEASE_FILE}: {exc}") from exc

    if expected_id is not None and release.release_id != expected_id:
        raise ReleaseError(f"{root}: release id {release.release_id!r} does not match the bundle's pin {expected_id!r}")
    return release.model_copy(update={"release_sha256": release_sha256(root)})


def release_sha256(root: Path) -> str:
    """Hash the release files in a fixed order.

    Absent ``routes.json`` and ``refs.json`` contribute an empty payload. Problem files are
    included in name order.
    """
    digest = hashlib.sha256()
    for relative in ("release.json", "rules.json", "routes.json", "aliases.json"):
        _feed(digest, relative, _file_bytes(root / relative))
    problems = root / PROBLEMS_DIR
    names = sorted(path.name for path in problems.glob("*.json")) if problems.is_dir() else []
    for name in names:
        _feed(digest, f"{PROBLEMS_DIR}/{name}", (problems / name).read_bytes())
    _feed(digest, REFS_FILE, _file_bytes(root / REFS_FILE))
    return digest.hexdigest()


def _file_bytes(path: Path) -> bytes:
    return path.read_bytes() if path.is_file() else b""


def _feed(digest: object, relative: str, data: bytes) -> None:
    digest.update(relative.encode("utf-8"))
    digest.update(b"\0")
    digest.update(data)
    digest.update(b"\0")


def _load_problems(directory: Path) -> dict[str, dict]:
    if not directory.is_dir():
        return {}
    problems = {}
    for path in sorted(directory.glob("*.json")):
        payload = _read_json(path)
        problem_id = payload.get("problem_id")
        if not problem_id:
            raise ReleaseError(f"{path}: certification record has no problem_id")
        if problem_id in problems:
            raise ReleaseError(f"{path}: duplicate certification for problem {problem_id!r}")
        problems[problem_id] = payload
    return problems


def _read_json(path: Path) -> dict:
    if not path.is_file():
        raise ReleaseError(f"{path}: missing")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ReleaseError(f"{path}: invalid JSON: {exc}") from exc
