"""Mutually exclusive CEL rules using the workload label priority from common.contract."""

from dataclasses import dataclass

from baselines.common import contract

GROUPING_LABELS: tuple[str, ...] = (*contract.WORKLOAD_LABELS, contract.POD_LABEL, contract.ENDPOINT_LABEL)
"""Workload labels first, then pod, then HTTP route; route labels are not repair targets."""

TIMEFRAME_S = 6 * 3600
"""Keep incidents open for the run horizon; repeated faults on one workload may merge."""

LEFTOVER_RULES: tuple[str, ...] = (
    "AstronomyShopTelemetryDown",
    "HighRequestErrorRate",
    "HighRequestRate",
)
"""Alerts lacking grouping labels remain unassigned."""


@dataclass(frozen=True)
class Rule:
    """One Keep correlation rule: its name, its CEL body, and what has to agree to be one incident."""

    name: str
    cel: str
    grouping_criteria: tuple[str, ...]


def _rule(label: str, outranked_by: tuple[str, ...]) -> Rule:
    """The rule for one grouping label: match it, and refuse every label ranked above it."""
    clauses = [f"has(labels.{label})"] + [f"!has(labels.{other})" for other in outranked_by]
    return Rule(name=f"marathon-by-{label}", cel=" && ".join(clauses), grouping_criteria=(f"labels.{label}",))


RULES: tuple[Rule, ...] = tuple(_rule(label, GROUPING_LABELS[:rank]) for rank, label in enumerate(GROUPING_LABELS))
