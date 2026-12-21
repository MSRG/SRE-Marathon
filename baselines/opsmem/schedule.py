"""Which incident OpsMem works on next, and whether the turn has room for another model call."""

from baselines import lifecycle
from baselines.common import workspace
from baselines.common.clock import TurnClock
from baselines.common.tools import Session
from baselines.opsmem.diagnose import CaseState, Cursor, Library, resonance_due
from baselines.rag import __main__ as b2r

CALL_S = 15.0
"""What one method call is allowed for."""

EMBED_S = 10.0
"""What a resonance is allowed for besides its model call."""

TOOL_S = 10.0
"""What the tool call after an expert's content call is allowed for."""


def queue(
    checkpoint: workspace.Checkpoint, cases: dict[str, CaseState], tick: lifecycle.Tick, skip: frozenset[str]
) -> list[str]:
    """The incidents waiting for a diagnosis call, first to be served first."""
    born = {str(alert["alert_id"]): float(alert.get("fired_at_s") or 0.0) for alert in tick.alerts.get("alerts", [])}
    waiting = [
        incident
        for incident in checkpoint.open_incidents
        if incident.id not in skip
        and not incident.diagnosed
        and not (incident.id in cases and cases[incident.id].cursor in (Cursor.DONE, Cursor.FAILED))
        and (tick.firing is None or tick.firing.intersection(incident.alert_ids))
    ]

    def order(incident: workspace.Incident) -> tuple[bool, float]:
        in_flight = incident.id in cases and cases[incident.id].in_flight
        return (not in_flight, -min((born.get(alert_id, 0.0) for alert_id in incident.alert_ids), default=0.0))

    return [incident.id for incident in sorted(waiting, key=order)]


def allows_call(clock: TurnClock, checkpoint: workspace.Checkpoint, session: Session, needs_s: float) -> bool:
    """Whether a step that needs `needs_s` may start: the turn can finish it and still close, and tokens remain."""
    return clock.allows(lifecycle.reserve_s(checkpoint) + needs_s) and session.tokens_used < b2r.BUDGET.max_tokens


def step_s(case: CaseState, library: Library) -> float:
    """What a case's next step is allowed for: its model call, and whatever else it does besides."""
    if resonance_due(case, library):
        return CALL_S + EMBED_S
    return CALL_S + (TOOL_S if case.next_step_calls_a_tool else 0.0)
