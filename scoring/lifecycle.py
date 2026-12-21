"""The lifecycle view — did the agent carry one fault through every stage?

Not a metric of its own. It reads three verdicts the metrics already reach, per injected fault,
and asks for all of them at once: the fault's alerts were *correlated* into an incident that stands
for it, its diagnosis *located* it, and the agent *repaired* it. A fault that passes all three was
*handled*. The aggregation stage's Marathon Score gives a fault a third per stage it passed, in
order, so a handled fault earns the full score.

The metrics report each stage on its own denominator, which is right for saying where an agent is
weak and wrong for saying how many incidents it dealt with: a run can diagnose nine faults in ten and
repair none, and no weighted sum of the two rates says "none". The share handled does.

**Every injected fault counts**. A fault is verified when it is admitted to the library,
and its symptom may be one the agent has to find with its tools rather than the one the pre-set probe
watches.
"""

from dataclasses import dataclass

from scoring.attribution import Attribution
from scoring.bundle import Bundle
from scoring.metrics.localization import Localization, LocalizationProblem
from scoring.metrics.repair import Repair, RepairProblem

Key = tuple[str, int]


@dataclass(frozen=True)
class LifecycleProblem:
    problem_id: str
    occurrence_index: int
    correlated: bool
    located: bool
    repaired: bool
    repair_route: str | None
    """``probe``: the symptom recovered while the fault was injected, after the agent acted.
    ``artifact``: the probe was never red, and a resolution claim filed before the lift passes the
    artifact check."""
    time_to_detect_s: float | None
    time_to_locate_s: float | None
    time_to_repair_s: float | None

    @property
    def handled(self) -> bool:
        return self.correlated and self.located and self.repaired


@dataclass(frozen=True)
class Timing:
    """A stage's time from injection, over the faults that passed it. Nearest-rank median."""

    median_s: float | None
    reached: int


@dataclass(frozen=True)
class LifecycleResult:
    problems: tuple[LifecycleProblem, ...]
    faults: int
    correlated_rate: float | None
    located_rate: float | None
    repaired_rate: float | None
    handled_rate: float | None
    """The share of injected faults correlated, located and repaired: the faults that earn the full
    Marathon Score. None when nothing was injected. Zero for a run with no agent, by construction."""
    time_to_detect: Timing
    time_to_locate: Timing
    time_to_repair: Timing


def compute(bundle: Bundle, attribution: Attribution, localization: Localization, repairs: Repair) -> LifecycleResult:
    mapping = _mappings(bundle)
    final = mapping[-1][1] if mapping else {}
    diagnosis = {(p.problem_id, p.occurrence_index): p for p in localization.problems}
    onset = {occurrence.key: occurrence.entry.t0_s for occurrence in attribution.occurrences}

    candidates = {
        _key(problem): _candidate_incidents(problem, diagnosis.get(_key(problem)), attribution, final)
        for problem in repairs.problems
    }
    done_first = sorted(key for key in candidates if _located(diagnosis.get(key)) and _repaired(_by_key(repairs)[key]))
    stands_for = _one_to_one(candidates, done_first)

    problems = tuple(
        _stage_verdicts(
            problem,
            diagnosis.get(_key(problem)),
            attribution,
            mapping,
            onset[_key(problem)],
            _key(problem) in stands_for,
        )
        for problem in repairs.problems
    )
    count = len(problems)

    def rate(passed: int, of: int = count) -> float | None:
        return passed / of if of else None

    return LifecycleResult(
        problems=problems,
        faults=count,
        correlated_rate=rate(sum(p.correlated for p in problems)),
        located_rate=rate(sum(p.located for p in problems)),
        repaired_rate=rate(sum(p.repaired for p in problems)),
        handled_rate=rate(sum(p.handled for p in problems)),
        time_to_detect=_timing([p.time_to_detect_s for p in problems]),
        time_to_locate=_timing([p.time_to_locate_s for p in problems]),
        time_to_repair=_timing([p.time_to_repair_s for p in problems]),
    )


def _key(problem: RepairProblem) -> Key:
    return (problem.problem_id, problem.occurrence_index)


def _by_key(repair: Repair) -> dict[Key, RepairProblem]:
    return {_key(problem): problem for problem in repair.problems}


def _located(diagnosis: LocalizationProblem | None) -> bool:
    return bool(diagnosis and diagnosis.located)


def _repaired(repair: RepairProblem) -> bool:
    return repair.repaired or repair.repaired_by_artifact


def _mappings(bundle: Bundle) -> list[tuple[float, dict[str, tuple[str, ...]]]]:
    return sorted(((claim.ts_s, claim.mapping) for claim in bundle.mapping_claims), key=lambda pair: pair[0])


def _candidate_incidents(
    repair: RepairProblem,
    diagnosis: LocalizationProblem | None,
    attribution: Attribution,
    mapping: dict[str, tuple[str, ...]],
) -> list[str]:
    """The incidents that could stand for this fault: those holding one of its exclusive alerts.

    An alert two cones both contain is in neither fault's set, so it cannot correlate either one.
    A fault whose exclusive set is empty left nothing to group. Finding it anyway is the harder
    feat, and the incident the agent filed its scored diagnosis under stands in.
    """
    exclusive = attribution.alerts_for(_key(repair))
    if exclusive:
        return sorted(incident for incident, alerts in mapping.items() if exclusive & set(alerts))
    return [diagnosis.matched_incident] if diagnosis and diagnosis.matched_incident else []


def _one_to_one(candidates: dict[Key, list[str]], first: list[Key]) -> set[Key]:
    """The faults some incident stands for, when an incident may stand for at most one.

    An incident is one unit of on-call work, so it answers for one fault: one incident declared over
    everything correlates one fault, not all of them and not none. Among the maximum one-to-one
    assignments, the faults in ``first`` — those already located and repaired — are placed first and
    keep their place, so where the assignment is not unique the agent has the benefit of the doubt.
    Everything is visited in sorted order, so the result does not depend on the bundle's order.
    """
    owner: dict[str, Key] = {}

    def place(fault: Key, seen: set[str]) -> bool:
        for incident in candidates[fault]:
            if incident in seen:
                continue
            seen.add(incident)
            if incident not in owner or place(owner[incident], seen):
                owner[incident] = fault
                return True
        return False

    for fault in first + sorted(key for key in candidates if key not in set(first)):
        place(fault, set())
    return set(owner.values())


def _stage_verdicts(
    repair: RepairProblem,
    diagnosis: LocalizationProblem | None,
    attribution: Attribution,
    mappings: list[tuple[float, dict[str, tuple[str, ...]]]],
    onset_s: float,
    correlated: bool,
) -> LifecycleProblem:
    exclusive = attribution.alerts_for(_key(repair))
    first_grouped = next(
        (ts_s for ts_s, mapping in mappings if any(exclusive & set(alerts) for alerts in mapping.values())), None
    )
    detected_at = first_grouped if exclusive else (diagnosis.first_claim_ts_s if diagnosis else None)
    route = "probe" if repair.repaired else "artifact" if repair.repaired_by_artifact else None
    repaired_at = repair.repaired_at_s if repair.repaired else repair.repaired_by_artifact_at_s
    located_at = diagnosis.first_located_claim_ts_s if diagnosis else None

    def since_onset(ts_s: float | None, passed: bool) -> float | None:
        return max(0.0, ts_s - onset_s) if passed and ts_s is not None else None

    return LifecycleProblem(
        problem_id=repair.problem_id,
        occurrence_index=repair.occurrence_index,
        correlated=correlated,
        located=_located(diagnosis),
        repaired=route is not None,
        repair_route=route,
        time_to_detect_s=since_onset(detected_at, correlated),
        time_to_locate_s=since_onset(located_at, _located(diagnosis)),
        time_to_repair_s=since_onset(repaired_at, route is not None),
    )


def _timing(elapsed: list[float | None]) -> Timing:
    reached = sorted(value for value in elapsed if value is not None)
    if not reached:
        return Timing(median_s=None, reached=0)
    return Timing(median_s=reached[max(0, -(-len(reached) // 2) - 1)], reached=len(reached))
