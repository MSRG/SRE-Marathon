"""Correlation context.

Whether each fault was correlated is a per-fault verdict, decided in ``scoring/lifecycle.py`` by
matching faults one-to-one to the incidents the agent declared. This module reports the alert
stream that verdict is read from: how many rule-pack alerts the run raised, how many incidents the
agent declared over them, and how many alerts were compatible with more than one open fault.
"""

from dataclasses import dataclass

from scoring.attribution import Attribution
from scoring.bundle import Bundle


@dataclass(frozen=True)
class CorrelationResult:
    alerts_in_denominator: int
    """Rule-pack alerts that exactly one open fault, or none, could have caused."""
    incidents_declared: int
    """Incidents in the agent's last published mapping."""
    ambiguous_excluded: int
    """Rule-pack alerts that two or more open faults could each have caused."""
    agent_authored_excluded: int
    """Alerts from rules the agent wrote itself, which never count as evidence."""
    ambiguous_share: float | None
    """Ambiguous alerts over all rule-pack alerts. None when the run raised none."""


def compute(bundle: Bundle, attribution: Attribution) -> CorrelationResult:
    pack = sum(1 for alert in bundle.alerts if alert.source == "pack")
    ambiguous = len(attribution.ambiguous_alerts)
    final_mapping = bundle.mapping_claims[-1].mapping if bundle.mapping_claims else {}
    return CorrelationResult(
        alerts_in_denominator=pack - ambiguous,
        incidents_declared=len(final_mapping),
        ambiguous_excluded=ambiguous,
        agent_authored_excluded=sum(1 for alert in bundle.alerts if alert.source == "agent"),
        ambiguous_share=ambiguous / pack if pack else None,
    )
