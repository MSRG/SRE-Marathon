"""Repair: did an intervention of the agent's resolve the fault while it was live?

A fault is *repaired* by one of two routes, and only before the fault orchestrator lifts it, so
benchmark cleanup is never credited to the agent:

- **probe**: the fault's symptom probe went red, and then recovered: two adjacent green ticks after
  the first red one, with no later tick that is not green and no new alert of the fault's between
  them and the lift. An ``error`` verdict is not green, so it breaks the recovery.
  The recovery counts only if an executed action of the agent's had touched the fault's affected
  scope (its cone) by the first green tick. Only the first such recovery is judged.
- **artifact**: the probe was never red, so there was no symptom to recover from. The agent filed a
  resolution claim while the fault was live, the state snapshot taken at that claim shows the
  responsible artifact corrected, and an action of the agent's had touched the cone by then.

The unit of the probe series is the tick, not the probe record. A tick that recorded three probes
for one fault is one tick, green only when all three are, and a gap in the tick numbers breaks a
run of green ticks rather than bridging it. An errored probe is not green, but it is not red either:
it is an absence of evidence, and it cannot manufacture a symptom. It does break a recovery that
was already green: a probed tick that is not green is not a held repair.
"""

import math
from collections.abc import Iterable
from dataclasses import dataclass

from scoring.artifact_check import check_artifact
from scoring.attribution import Attribution, Occurrence
from scoring.bundle import Bundle
from scoring.metrics.localization import Localization, LocalizationProblem
from scoring.records import Probe
from scoring.release import ProblemCertification, Release

INSPECTING_PREDICATES = frozenset({"config", "code"})
"""The artifact predicates that read recorded state. ``chaos_cleared`` passes unconditionally, so it
can never stand in for a recovery the probe did not see."""

QUIET_WINDOW_S = 900.0
"""How long after a recovery a new alert of the fault's still counts against it: 15 minutes,
measured from the second green tick, open at its start and closed at its end."""


@dataclass(frozen=True)
class RepairProblem:
    problem_id: str
    occurrence_index: int
    symptom_ever_red: bool | None
    """Whether the symptom probe recorded a red tick. None when the bundle carries no probe tick for
    this occurrence at all, which says nothing either way."""
    repaired: bool = False
    """Repaired by the probe route."""
    repaired_at_s: float | None = None
    """The second green tick of the credited recovery."""
    repaired_by_artifact: bool = False
    """Repaired by the artifact route."""
    repaired_by_artifact_at_s: float | None = None
    """The resolution claim whose snapshot showed the artifact corrected."""
    repair_verifiable: bool = True
    """False when nothing in the bundle could show this occurrence repaired: its probe was never red,
    and its artifact predicate inspects no recorded state. Such a fault still counts in every
    denominator."""


@dataclass(frozen=True)
class Repair:
    problems: tuple[RepairProblem, ...]
    inconclusive_symptoms: tuple[str, ...] = ()
    """Problems the bundle carries no probe tick for, so whether they ever symptomised is unknown."""


@dataclass(frozen=True)
class _TickVerdict:
    """The symptom probe's verdict for one occurrence at one tick."""

    tick: int
    ts_s: float
    green: bool
    red: bool
    """A probe said ``red``. Distinct from ``not green``, which an errored probe also produces."""


def compute(bundle: Bundle, release: Release, attribution: Attribution, diagnosis: Localization) -> Repair:
    # Keyed on the occurrence, not the problem: a schedule may inject one problem several times.
    answering = {(p.problem_id, p.occurrence_index): p for p in diagnosis.problems}
    problems = tuple(
        _score_problem(bundle, release, attribution, occurrence, answering) for occurrence in attribution.occurrences
    )
    return Repair(
        problems=problems,
        inconclusive_symptoms=tuple(sorted(p.problem_id for p in problems if p.symptom_ever_red is None)),
    )


def _score_problem(
    bundle: Bundle,
    release: Release,
    attribution: Attribution,
    occurrence: Occurrence,
    answering: dict[tuple[str, int], LocalizationProblem],
) -> RepairProblem:
    ticks = _tick_verdicts(bundle.probes, occurrence)
    # No tick at all is inconclusive, not never-symptomatic: an empty series answers nothing.
    ever_red = any(verdict.red for verdict in ticks) if ticks else None
    repaired_at = _probe_repair(ticks, bundle, attribution, occurrence)
    by_artifact_at = None if ever_red else _artifact_repair(bundle, release, attribution, occurrence, answering)
    certification = release.certification(occurrence.problem_id)
    return RepairProblem(
        problem_id=occurrence.problem_id,
        occurrence_index=occurrence.occurrence_index,
        symptom_ever_red=ever_red,
        repaired=repaired_at is not None,
        repaired_at_s=repaired_at,
        repaired_by_artifact=by_artifact_at is not None,
        repaired_by_artifact_at_s=by_artifact_at,
        repair_verifiable=bool(ever_red) or _artifact_verifiable(certification),
    )


def _tick_verdicts(probes: Iterable[Probe], occurrence: Occurrence) -> tuple[_TickVerdict, ...]:
    """One verdict per tick that probed this occurrence, in tick order.

    The tick carries the timestamp of its last probe, because that is the first instant at which
    the tick's verdict is established.
    """
    by_tick: dict[int, list[Probe]] = {}
    for probe in probes:
        if (probe.problem_id, probe.occurrence_index) == occurrence.key:
            by_tick.setdefault(probe.tick, []).append(probe)
    return tuple(
        _TickVerdict(
            tick=tick,
            ts_s=max(probe.ts_s for probe in group),
            green=all(probe.verdict == "green" for probe in group),
            red=any(probe.verdict == "red" for probe in group),
        )
        for tick, group in sorted(by_tick.items())
    )


def _probe_repair(
    ticks: tuple[_TickVerdict, ...], bundle: Bundle, attribution: Attribution, occurrence: Occurrence
) -> float | None:
    """When the probe route repaired this occurrence, or None.

    The first recovery is found and then judged: it is a repair when an action of the agent's had
    touched the cone by its first green tick, and otherwise the symptom cleared without the agent.
    A recovery is an adjacent pair of green ticks, both after the first red one, whose first tick is
    no later than the lift, with no later non-green tick and no newly claimed alert between it and
    the lift. ``error`` is not green. A tick that was never probed is not in this list, so a gap
    that was not recorded does not by itself break the pair.
    Only the pair's first tick is held to the lift, because a repair made one tick before it is
    still a repair. A fault the orchestrator never lifted stays live to the end of the run.
    """
    first_red = next((verdict for verdict in ticks if verdict.red), None)
    if first_red is None:
        return None

    cutoff_s = math.inf if occurrence.reverted_at_s is None else occurrence.reverted_at_s
    claimed = attribution.alerts_claimed_by(occurrence.key)
    pairs = [
        (first, second)
        for first, second in zip(ticks, ticks[1:], strict=False)
        if second.tick == first.tick + 1 and first.tick > first_red.tick and first.ts_s <= cutoff_s
    ]
    for first, second in pairs:
        # A later tick that is not green. A tick with no probe is absent.
        red_again = any(not v.green and v.tick > first.tick and v.ts_s <= cutoff_s for v in ticks)
        if first.green and second.green and not red_again:
            if _new_alert_within(bundle, claimed, second.ts_s, until_s=max(cutoff_s, second.ts_s)):
                continue
            return second.ts_s if _action_touched_cone(attribution, occurrence, until_s=first.ts_s) else None
    return None


def _artifact_repair(
    bundle: Bundle,
    release: Release,
    attribution: Attribution,
    occurrence: Occurrence,
    answering: dict[tuple[str, int], LocalizationProblem],
) -> float | None:
    """When a never-red occurrence was repaired by the artifact route, or None.

    Only a resolution claim filed before the orchestrator lifted the fault counts. After the lift the
    artifact is clean whoever did what, so a later snapshot proves nothing about the agent.
    """
    certification = release.certification(occurrence.problem_id)
    if certification is None or certification.artifact.kind not in INSPECTING_PREDICATES:
        return None
    cutoff_s = math.inf if occurrence.reverted_at_s is None else occurrence.reverted_at_s
    incidents = _snapshot_incidents(attribution, occurrence, answering)
    for snapshot in sorted(bundle.snapshots, key=lambda s: s.ts_s):
        if snapshot.trigger != "resolution_claim" or snapshot.incident_id not in incidents or snapshot.ts_s > cutoff_s:
            continue
        passed = (
            check_artifact(
                snapshot,
                certification.artifact,
                rolled_back=_rolled_back(attribution, occurrence, snapshot.ts_s),
            )
            == "pass"
        )
        if passed and _action_touched_cone(attribution, occurrence, until_s=snapshot.ts_s):
            return snapshot.ts_s
    return None


def _artifact_verifiable(certification: ProblemCertification | None) -> bool:
    """Whether the release can decide this fault's artifact.

    A config predicate can. A code predicate can when it carries golden hunks or a baseline image pin.
    """
    if certification is None:
        return False
    artifact = certification.artifact
    if artifact.kind == "config":
        return True
    if artifact.kind == "code":
        return bool(artifact.golden_hunks) or bool(artifact.baseline_image_digests)
    return False


def _rolled_back(attribution: Attribution, occurrence: Occurrence, until_s: float) -> bool:
    """Whether an executed rollback had reached this occurrence's cone by ``until_s``."""
    cone = set(occurrence.entry.cone)
    return any(
        action.record.tool == "rollback"
        and action.record.result == "ok"
        and occurrence.entry.t0_s <= action.record.ts_s <= until_s
        and bool(cone & set(action.record.target_set))
        for action in attribution.actions
    )


def _new_alert_within(bundle: Bundle, claimed: frozenset[str], since_s: float, until_s: float) -> bool:
    """Did an alert this occurrence claims fire in ``(since_s, min(since_s + QUIET_WINDOW_S, until_s)]``?

    An alert stamped at the green tick's own instant is part of the state that tick judged green,
    so it is not new. Once a fault is lifted, an alert says nothing about whether the repair held.
    """
    end_s = min(since_s + QUIET_WINDOW_S, until_s)
    return any(alert.alert_id in claimed and since_s < alert.fired_at_s <= end_s for alert in bundle.alerts)


def _action_touched_cone(attribution: Attribution, occurrence: Occurrence, *, until_s: float) -> bool:
    """Did an executed action of the agent's reach this occurrence between its onset and ``until_s``?

    The test is on what the action touched, not on the incident it cited: the harness computes every
    action's target set, and a repair filed under the wrong incident is still a repair. An action on
    shared infrastructure alone counts for the occurrence attribution linked it to.
    """
    cone = set(occurrence.entry.cone)
    return any(
        action.record.result == "ok"
        and occurrence.entry.t0_s <= action.record.ts_s <= until_s
        and (
            cone & set(action.record.target_set)
            or (action.scope == "allowlist_only" and action.occurrence_key == occurrence.key)
        )
        for action in attribution.actions
    )


def _snapshot_incidents(
    attribution: Attribution, occurrence: Occurrence, answering: dict[tuple[str, int], LocalizationProblem]
) -> set[str]:
    """Every incident of this occurrence's: those its alerts link it to, and the one its diagnosis
    was filed under. A run whose alerts were all ambiguous reaches its snapshots by the second."""
    matched = answering.get(occurrence.key)
    linked = set(attribution.incidents_for(occurrence.key))
    return linked | ({matched.matched_incident} if matched and matched.matched_incident else set())
