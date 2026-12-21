"""Load fault definitions, recovery predicates, and scheduling eligibility."""

from dataclasses import dataclass
from pathlib import Path

import yaml

from harness.config import ProblemSpec, _problem_spec
from harness.errors import EpisodeError
from scoring.release import ArtifactPredicate

DISTINCTIVE = "distinctive"
DECLARED_SILENT = "declared_silent"
SHARED_SIGNATURE = "shared_signature"
"""The three coverage states a problem's alert signature can be in: one no other problem shares, none at all (declared silent), or one shared with named siblings."""


@dataclass(frozen=True)
class LibraryProblem:
    """One library entry: the problem's ground truth, its artifact oracle, and its coverage state."""

    spec: ProblemSpec
    artifact: ArtifactPredicate
    schedulable: bool
    alert_silent: bool = False
    """Declared telemetry-only: this problem is expected to fire no pack alert, so certification writes an empty signature rather than refusing it, and refuses the declaration if the measurement fires anything."""
    shared_signature_with: tuple[str, ...] = ()
    """Declared indistinguishable from these siblings: this problem fires, but no label shape separates it from them, so certification records the collision instead of hiding it behind a declaration of silence."""

    @property
    def coverage(self) -> str:
        if self.alert_silent:
            return DECLARED_SILENT
        return SHARED_SIGNATURE if self.shared_signature_with else DISTINCTIVE


def load_library(path: str | Path) -> dict[str, LibraryProblem]:
    """Parse the oracle library into ``problem_id -> LibraryProblem``."""
    source = Path(path)
    if not source.is_file():
        raise EpisodeError(f"{source}: no such oracle library")
    raw = yaml.safe_load(source.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or "problems" not in raw:
        raise EpisodeError(f"{source}: expected a mapping with a 'problems' list")

    library: dict[str, LibraryProblem] = {}
    try:
        for entry in raw["problems"]:
            spec = _problem_spec(entry)
            if spec.problem_id in library:
                raise ValueError(f"duplicate problem_id {spec.problem_id!r}")
            library[spec.problem_id] = LibraryProblem(
                spec=spec,
                artifact=ArtifactPredicate(**entry["artifact"]),
                schedulable=_flag(entry, "schedulable", True),
                alert_silent=_flag(entry, "alert_silent", False),
                shared_signature_with=_siblings(entry),
            )
    except (KeyError, TypeError, ValueError) as exc:
        raise EpisodeError(f"{source}: {exc}") from exc
    return library


def _flag(entry: dict, key: str, default: bool) -> bool:
    """A declared boolean, or the default."""
    value = entry.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"{entry.get('problem_id')}: {key} must be true or false, not {value!r}")
    return value


def _siblings(entry: dict) -> tuple[str, ...]:
    """The declared shared-signature set, checked for shape and for conflict with ``alert_silent``."""
    value = entry.get("shared_signature_with", ())
    if not isinstance(value, (list, tuple)) or not all(isinstance(one, str) for one in value):
        raise ValueError(f"{entry.get('problem_id')}: shared_signature_with must be a list of problem ids")
    if value and entry.get("alert_silent"):
        raise ValueError(
            f"{entry.get('problem_id')}: alert_silent and shared_signature_with are different coverage"
            " states; declare one of them"
        )
    return tuple(value)
