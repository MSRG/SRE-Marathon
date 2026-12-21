"""Localization: which claim answers each fault, and does it locate it?

A fault is *located* when the diagnosis scored for it names exactly its culprit services and its
responsible artifact, with artifact strings compared through the release's alias table.

A claim reaches a fault directly, by matching the ledger's own tuple. Each committed claim answers
at most one occurrence: among those open when it was filed and that it names something real about,
the one it fits best. Each occurrence is then scored on the best-fitting incident's last such claim.
Routing a claim through the incident that correlation matched would charge a grouping error twice,
and a fault whose alerts were all ambiguous could never be located at all.

"Fits best" weighs services 0.3, category 0.3 and artifact 0.4. The category never decides whether
a fault is located. When two incidents fit equally, the one whose claim locates the fault — right
services and right artifact — is scored before the one that does not, and only then the incident id.
"""

from dataclasses import dataclass

from scoring.attribution import Attribution, Occurrence
from scoring.bundle import Bundle
from scoring.records import RcaClaim
from scoring.release import AliasTable

SERVICES_WEIGHT = 0.3
CATEGORY_WEIGHT = 0.3
ARTIFACT_WEIGHT = 0.4
"""How closely a claim fits an occurrence, used only to choose among claims."""


@dataclass(frozen=True)
class LocalizationProblem:
    problem_id: str
    occurrence_index: int
    services_correct: bool
    artifact_correct: bool
    claimed: bool
    """False when no committed claim was assigned to this occurrence."""
    matched_incident: str | None
    """The incident whose claim was scored, or None when nothing was assigned."""
    matched_claims: int
    """How many committed claims were assigned to this occurrence, across every incident."""
    first_claim_ts_s: float | None = None
    """The earliest committed claim assigned to this occurrence, right or wrong."""
    first_located_claim_ts_s: float | None = None
    """The earliest such claim with services and artifact both right: when the agent located it."""

    @property
    def located(self) -> bool:
        """The scored claim named the right services and the right artifact."""
        return self.services_correct and self.artifact_correct


@dataclass(frozen=True)
class Localization:
    problems: tuple[LocalizationProblem, ...]


@dataclass(frozen=True)
class _Assignment:
    """One committed claim and the single occurrence it answers for."""

    claim: RcaClaim
    occurrence: Occurrence
    fit: float


def compute(bundle: Bundle, attribution: Attribution, aliases: AliasTable = AliasTable()) -> Localization:
    assignments = _assign(bundle.rca_claims, attribution.occurrences, aliases)
    return Localization(
        problems=tuple(_score_problem(occurrence, assignments, aliases) for occurrence in attribution.occurrences)
    )


def _assign(
    claims: tuple[RcaClaim, ...], occurrences: tuple[Occurrence, ...], aliases: AliasTable
) -> tuple[_Assignment, ...]:
    """Give each committed claim the one occurrence it answers for, or none.

    A claim is a candidate for an occurrence that was injected and not yet reverted when the claim
    was filed, and that it names something real about: a service the occurrence actually affected,
    or the occurrence's own culprit artifact. The window closes at the revert instant. The 60-second
    grace belongs to alert attribution, not to a diagnosis filed after the lift. A claim that names
    neither a real service nor the culprit artifact, say one that guessed only a category, answers
    nothing, rather than attaching itself to whichever fault happened to be open.

    Among the candidates the claim takes the one it fits best. Ties go to the occurrence injected
    earlier, then to its key, so the answer never depends on the ledger's order.
    """
    assignments = []
    for claim in claims:
        if not claim.committed:
            continue
        candidates = [
            _Assignment(claim=claim, occurrence=o, fit=_fit(claim, o, aliases))
            for o in occurrences
            if _accepts_claim_at(o, claim.ts_s) and _names_something_real(claim, o, aliases)
        ]
        if candidates:
            assignments.append(min(candidates, key=lambda a: (-a.fit, a.occurrence.entry.t0_s, a.occurrence.key)))
    return tuple(assignments)


def _names_something_real(claim: RcaClaim, occurrence: Occurrence, aliases: AliasTable) -> bool:
    """Whether this claim says anything specific to this occurrence."""
    return bool(set(claim.services) & set(occurrence.entry.services)) or aliases.artifact_equal(
        claim.artifact, occurrence.entry.culprit_ref
    )


def _score_problem(
    occurrence: Occurrence, assignments: tuple[_Assignment, ...], aliases: AliasTable
) -> LocalizationProblem:
    """Score one occurrence on the best-fitting incident's last claim about it.

    Grouping by incident first stops a stray diagnosis filed under a second incident from
    overwriting the answer the agent committed under the first. Within one incident the last claim
    is the answer, because earlier ones are working notes. Between incidents, a claim that locates
    the fault — the right services and the right artifact — comes before one that does not, then
    the closer fit, then the incident id. Category takes part in the fit and not in that boolean,
    so two fits of 0.7 do not let a category-only match outrank a services match.
    """
    mine = [a for a in assignments if a.occurrence.key == occurrence.key]
    if not mine:
        return LocalizationProblem(
            problem_id=occurrence.problem_id,
            occurrence_index=occurrence.occurrence_index,
            services_correct=False,
            artifact_correct=False,
            claimed=False,
            matched_incident=None,
            matched_claims=0,
        )

    answers = {assignment.claim.incident_id: assignment for assignment in mine}
    incident, answer = min(answers.items(), key=lambda item: _incident_rank(item, aliases))
    services, _, artifact = _components(answer.claim, occurrence, aliases)
    return LocalizationProblem(
        problem_id=occurrence.problem_id,
        occurrence_index=occurrence.occurrence_index,
        services_correct=services,
        artifact_correct=artifact,
        claimed=True,
        matched_incident=incident,
        matched_claims=len(mine),
        first_claim_ts_s=min(a.claim.ts_s for a in mine),
        first_located_claim_ts_s=min(
            (a.claim.ts_s for a in mine if _locates(a.claim, occurrence, aliases)), default=None
        ),
    )


def _accepts_claim_at(occurrence: Occurrence, ts_s: float) -> bool:
    """Whether a diagnosis filed at ``ts_s`` is still about this live occurrence.

    Injected, and not filed after the revert. There is no grace period.
    """
    if ts_s < occurrence.entry.t0_s:
        return False
    return occurrence.reverted_at_s is None or ts_s <= occurrence.reverted_at_s


def _incident_rank(item: tuple[str, _Assignment], aliases: AliasTable) -> tuple[bool, float, str]:
    """Order incidents so a locating claim outranks an equal fit that does not locate."""
    incident_id, assignment = item
    services, _, artifact = _components(assignment.claim, assignment.occurrence, aliases)
    return (not (services and artifact), -assignment.fit, incident_id)


def _fit(claim: RcaClaim, occurrence: Occurrence, aliases: AliasTable) -> float:
    services, category, artifact = _components(claim, occurrence, aliases)
    return SERVICES_WEIGHT * services + CATEGORY_WEIGHT * category + ARTIFACT_WEIGHT * artifact


def _components(claim: RcaClaim, occurrence: Occurrence, aliases: AliasTable) -> tuple[bool, bool, bool]:
    entry = occurrence.entry
    return (
        set(claim.services) == set(entry.services),
        aliases.category_equal(claim.category, entry.category),
        aliases.artifact_equal(claim.artifact, entry.culprit_ref),
    )


def _locates(claim: RcaClaim, occurrence: Occurrence, aliases: AliasTable) -> bool:
    services, _, artifact = _components(claim, occurrence, aliases)
    return services and artifact
