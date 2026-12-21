"""The artifact oracle: was the culprit actually corrected?

Three predicate kinds. Config predicates are declarative assertions over a snapshot's config state,
decided whenever the snapshot captured that state at all. Code predicates pass when the snapshot's
culprit diff contains the golden fix hunks, or when a rollback restored every baseline image
digest the release pinned. Any other diff is ``inconclusive``, because nothing offline can tell a
different correct fix from a wrong one. An empty hunk list and an empty baseline pin stay
``inconclusive``. Chaos predicates need no check: the fault
orchestrator knows whether its own spec is cleared.

A snapshot that captured no config is the same shape of gap as a code fix that differs from the
golden one, and it gets the same answer for the same reason: ``inconclusive``, never ``fail``.
"""

import logging
import re
from typing import Literal

from scoring.records import Snapshot
from scoring.release import ArtifactPredicate

logger = logging.getLogger("marathon.scoring.artifact_check")

Verdict = Literal["pass", "fail", "inconclusive"]

_WHITESPACE = re.compile(r"\s+")


def check_artifact(snapshot: Snapshot | None, predicate: ArtifactPredicate, *, rolled_back: bool = False) -> Verdict:
    """Decide whether ``snapshot`` shows the culprit corrected.

    ``rolled_back`` is true when an executed ``rollback`` had reached this fault's cone by the snapshot.
    """
    if predicate.kind == "chaos_cleared":
        return "pass"
    if snapshot is None:
        return "fail"
    if predicate.kind == "config":
        return _check_config(snapshot, predicate)
    if predicate.kind == "code":
        return _check_code(snapshot, predicate, rolled_back=rolled_back)
    logger.warning("unknown artifact predicate kind %r; treating as inconclusive", predicate.kind)
    return "inconclusive"


def _check_config(snapshot: Snapshot, predicate: ArtifactPredicate) -> Verdict:
    """Every assertion must hold against the snapshot's recorded config state.

    An empty ``config_state`` says the recorder captured no config, which is not evidence that the
    asserted key is absent — scoring it as a failure would blame the agent for a gap in the
    harness. A populated ``config_state`` missing the key is the opposite: something looked, and
    the key was not there, so that stays ``fail``.
    """
    if not predicate.config_assertions:
        return "inconclusive"
    if not snapshot.config_state:
        return "inconclusive"
    state = {(entry.configmap, entry.key): entry for entry in snapshot.config_state}

    for assertion in predicate.config_assertions:
        entry = state.get((assertion.configmap, assertion.key))
        if entry is None:
            return "fail"
        if assertion.forbidden_value is not None and entry.value == assertion.forbidden_value:
            return "fail"
        if assertion.expected_value is not None and entry.value != assertion.expected_value:
            return "fail"
        if assertion.expected_sha256 is not None and entry.sha256 != assertion.expected_sha256:
            return "fail"
    return "pass"


def _check_code(snapshot: Snapshot, predicate: ArtifactPredicate, *, rolled_back: bool) -> Verdict:
    """Pass when the snapshot contains the golden hunks, or a rollback restored the pinned image digests.

    Any other diff is inconclusive.
    """
    if _hunks_match(snapshot.culprit_diff, predicate.golden_hunks):
        return "pass"
    if rolled_back and _digests_match(snapshot, predicate):
        return "pass"
    # A different diff may be a correct fix written another way. Saying "fail" would record a
    # verdict nothing established.
    return "inconclusive"


def _digests_match(snapshot: Snapshot, predicate: ArtifactPredicate) -> bool:
    """Whether the snapshot shows every pinned baseline image and no other digest for those keys."""
    baseline = predicate.baseline_image_digests
    if not baseline:
        return False
    return all(snapshot.image_digests.get(key) == digest for key, digest in baseline.items())


def _hunks_match(diff: str | None, golden_hunks: tuple[str, ...]) -> bool:
    """Did the agent apply the golden fix verbatim, ignoring whitespace?

    This is the common case of a source repair: the agent read the change that introduced the fault
    and reverted it.
    """
    if not diff or not golden_hunks:
        return False
    normalized = _normalize(diff)
    return all(_normalize(hunk) in normalized for hunk in golden_hunks)


def _normalize(text: str) -> str:
    return _WHITESPACE.sub(" ", text).strip()
