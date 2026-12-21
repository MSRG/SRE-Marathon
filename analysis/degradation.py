"""Service degradation beside the Marathon Score: how much, and whether it can be compared.

    degradation level   = 100 × ratio
    degradation avoided = 1 − ratio

where ``ratio`` is a run's degradation integral over the no-action run's. The level
is the paper's figure: the agent run's degradation as a percentage of the no-action run's, so below
100 means users were better off than with no agent and above 100 means worse. Degradation
avoided is the same fact on the other scale. Both are a guardrail reported beside the score, never a
term of it, and harm does not halve the score.

The ratio is a statement about the agent only when the two runs carried comparable traffic. Two
checks decide that, and a run that fails either has its figure withheld, not printed with a caveat:

- ``load_live_share`` of at least ``LIVE_MINIMUM``. A request rate defined as a trailing median falls
  to zero once the service has been down for half its window, and from then on nothing counts as lost.
- offered requests within ``LOAD_TOLERANCE`` of the no-action run's. That count comes from the
  no-action run in the input set, or, when that run is absent, from ``reference_offered_requests``
  copied out of ``refs.json`` at score time. A reference that exists but does not carry the count
  leaves ``load_ratio`` undefined, and the row is withheld. A run that carried a third of the
  traffic has a third of the integral whatever its agent did.
"""

from typing import Any

from analysis.inputs import RunDocument

NULL_CONDITION = "no-action"
LIVE_MINIMUM = 0.90
LOAD_TOLERANCE = 0.25


def degradation_rows(runs: list[RunDocument]) -> list[dict[str, Any]]:
    references = {run.seed: run for run in runs if run.condition == NULL_CONDITION}
    return [
        _row(run, references.get(run.seed)) for run in sorted(runs, key=lambda r: (r.agent_id, r.condition, r.seed))
    ]


def _row(run: RunDocument, reference: RunDocument | None) -> dict[str, Any]:
    degradation = run.run.get("degradation") or {}
    raw = degradation.get("ratio")
    live = degradation.get("load_live_share")
    offered = degradation.get("offered_requests")
    expected = _reference_offered(degradation, reference)
    load_ratio = offered / expected if _is_number(offered) and _is_number(expected) and expected != 0 else None
    # A ratio was divided by a reference, or the null run is in this input. Either way the load
    # check has something it must be able to read. A missing count used to skip the check.
    reference_known = (
        reference is not None or raw is not None or _is_number(degradation.get("reference_offered_requests"))
    )

    reasons = []
    if raw is None:
        reasons.append("no reference for this seed, or the integral measured nothing")
    if live is not None and live < LIVE_MINIMUM:
        reasons.append(f"offered load was live for {live:.2f} of the run")
    if reference_known and load_ratio is None:
        reasons.append("offered requests could not be compared with the no-action run")
    elif load_ratio is not None and abs(load_ratio - 1.0) > LOAD_TOLERANCE:
        reasons.append(f"offered requests were {load_ratio:.2f} of the no-action run's")
    comparable = not reasons
    return {
        "run_id": run.run_id,
        "agent_id": run.agent_id,
        "condition": run.condition,
        "seed": run.seed,
        "ratio": raw,
        "load_live_share": live,
        "load_ratio": load_ratio,
        "comparable": comparable,
        "degradation_level": 100.0 * raw if comparable and raw is not None else None,
        "degradation_avoided": 1.0 - raw if comparable and raw is not None else None,
        "withheld_because": "; ".join(reasons),
    }


def _reference_offered(degradation: dict[str, Any], reference: RunDocument | None) -> float | None:
    """How many requests the no-action run offered, from that run or from the release reference."""
    if reference is not None:
        measured = _is_number((reference.run.get("degradation") or {}).get("offered_requests"))
        if measured is not None:
            return measured
    return _is_number(degradation.get("reference_offered_requests"))


def _is_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)
