"""COCA (adapted) — a published code-aware diagnosis method, inside the lifecycle shell."""

import argparse
import logging
import sys
from dataclasses import asdict, dataclass, field

from baselines import lifecycle
from baselines.coca import codepoints, index, infer, paths, report
from baselines.coca.codepoints import CodeCache
from baselines.coca.infer import SolvedReport
from baselines.common import workspace
from baselines.common.clock import TurnClock
from baselines.common.tools import Session
from baselines.common.workspace import WorkspaceRoot
from baselines.rag.__main__ import BUDGET

logger = logging.getLogger("marathon.baselines.coca")

DIRECTORY = "coca"
STATE = "state.json"

ANALYSIS_TOOLS = tuple(dict.fromkeys((*report.REPORT_TOOLS, *paths.PATH_TOOLS)))
"""Every tool the method reaches for, all of them read tier."""

METHOD_S = 30.0
"""What a diagnosis needs on the clock, beyond the shell's reserve, to be started at all."""

ANALYSIS_S = 15.0
"""What Phases I and II may spend on one incident."""

CODE_CALL_S = 20.0
RCA_CALL_S = 40.0
"""What each model call needs on the clock, beyond the shell's reserve, to be started."""

MAX_ATTEMPTS = 3
"""How many unusable answers one incident may cost before the queue stops offering it."""


@dataclass
class State:
    """What the method remembers between ticks, beside the shell's checkpoint."""

    diagnosed_against: dict[str, list[str]] = field(default_factory=dict)
    """Per diagnosed incident, the alerts it held when it was diagnosed."""
    attempts: dict[str, int] = field(default_factory=dict)
    selections: dict[str, dict] = field(default_factory=dict)
    """Per incident, the Phase III answer and the alerts it was given for."""
    solved: list[dict] = field(default_factory=list)

    @classmethod
    def load(cls, root: WorkspaceRoot) -> "State":
        return cls(**root.read_json(STATE)) if root.file(STATE).exists() else cls()

    def save(self, root: WorkspaceRoot) -> None:
        root.atomic_write_json(STATE, asdict(self))


def run_turn(session: Session, checkpoint: workspace.Checkpoint, turn: int, clock: TurnClock) -> None:
    """One invocation: the shell opens, the method diagnoses what it has room for, the shell closes."""
    tick = lifecycle.open_tick(session, checkpoint, turn)
    try:
        # A decision the last turn had no room for goes first.
        lifecycle.decide_repairs(session, checkpoint, tick.alerts, clock)
        _diagnose_queue(session, checkpoint, tick, clock)
        lifecycle.decide_repairs(session, checkpoint, tick.alerts, clock)
    finally:
        lifecycle.close_tick(session, checkpoint)


def _diagnose_queue(session: Session, checkpoint: workspace.Checkpoint, tick: lifecycle.Tick, clock: TurnClock) -> None:
    """Diagnose waiting incidents, one at a time, while the turn and the token budget have room."""
    if not session.proxy_url:
        logger.warning("no model proxy is configured, so nothing is diagnosed")
        return
    root = WorkspaceRoot.from_environment().directory(DIRECTORY, create=True)
    state, cache = State.load(root), CodeCache.load(root)
    edges: paths.Edges | None = None
    for incident in _queue(checkpoint, state, tick.firing):
        if session.tokens_used >= BUDGET.max_tokens:
            logger.info("the token budget is spent, so nothing more is diagnosed this turn")
            return
        if not clock.allows(lifecycle.reserve_s(checkpoint) + METHOD_S):
            logger.info("%.0f s is too little to start a diagnosis in", clock.remaining())
            return
        edges = paths.observed_edges(session) if edges is None else edges
        _diagnose(session, checkpoint, incident, tick.alerts.get("alerts", []), edges, clock, root, state, cache)


def _queue(checkpoint: workspace.Checkpoint, state: State, firing: frozenset[str] | None) -> list[workspace.Incident]:
    """The incidents to diagnose, in order: never diagnosed, or holding alerts they did not hold then."""
    waiting = [
        incident
        for incident in checkpoint.open_incidents
        if set(incident.alert_ids) - set(state.diagnosed_against.get(incident.id, ()))
        and state.attempts.get(incident.id, 0) < MAX_ATTEMPTS
    ]
    return sorted(
        waiting,
        key=lambda incident: (
            firing is not None and not firing.intersection(incident.alert_ids),
            state.attempts.get(incident.id, 0),
        ),
    )


def _diagnose(
    session: Session,
    checkpoint: workspace.Checkpoint,
    incident: workspace.Incident,
    batch: list[dict],
    edges: paths.Edges,
    clock: TurnClock,
    root: WorkspaceRoot,
    state: State,
    cache: CodeCache,
) -> None:
    """COCA's four phases for one incident, ending in a published claim if the model gave one."""
    held = sorted(incident.alert_ids)
    issue = report.assemble(session, incident, batch)
    allowance = TurnClock(limit_s=min(ANALYSIS_S, clock.remaining() - lifecycle.CLOSING_S))
    sources = codepoints.code_points(issue, session, cache, allowance)
    found = paths.execution_paths(sources.points, edges, session, cache, allowance)
    cache.save()
    written = "\n".join(part for part in (issue.render(), sources.note()) if part)

    saved = state.selections.get(incident.id, {})
    if saved.get("alert_ids") == held:
        chosen = [method for method in index.indexed(found) if method.label in saved["methods"]]
    elif not found:
        chosen = []
    elif not clock.allows(lifecycle.reserve_s(checkpoint) + CODE_CALL_S):
        logger.info("%s: the code prompt does not fit this turn and waits for the next", incident.id)
        return
    else:
        chosen = index.select_methods(written, found, session)
        if chosen is None:
            _unusable(incident, state, root)
            return
        # Only a choice the model made is kept.
        state.selections[incident.id] = {"alert_ids": held, "methods": [method.label for method in chosen]}
        state.save(root)

    if not clock.allows(lifecycle.reserve_s(checkpoint) + RCA_CALL_S):
        logger.info("%s: the RCA call does not fit this turn and waits for the next", incident.id)
        return
    examples = infer.examples_for(written, incident.id, [SolvedReport(**earlier) for earlier in state.solved])
    workloads = {*issue.workloads, *(service for edge in edges for service in edge)}
    own = issue.workloads[0] if issue.workloads else None
    diagnosis = infer.infer(written, found, index.snippets(chosen), examples, workloads, own, session)
    if diagnosis is None or not lifecycle.publish_diagnosis(session, incident, diagnosis):
        _unusable(incident, state, root)
        return
    state.diagnosed_against[incident.id] = held
    state.attempts.pop(incident.id, None)
    state.selections.pop(incident.id, None)
    state.solved = [earlier for earlier in state.solved if earlier["incident_id"] != incident.id]
    state.solved.append(asdict(SolvedReport(incident.id, written[: infer.EXAMPLE_CHARS], dict(incident.rca or {}))))
    workspace.save(checkpoint)
    state.save(root)


def _unusable(incident: workspace.Incident, state: State, root: WorkspaceRoot) -> None:
    """Count one attempt: a model call came back with nothing the row could use."""
    state.attempts[incident.id] = state.attempts.get(incident.id, 0) + 1
    state.save(root)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="One invocation of the COCA (adapted) baseline.")
    parser.add_argument("--turn", type=int, required=True)
    arguments = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="agent: %(message)s")
    clock = TurnClock.from_environment()
    run_turn(Session.from_environment(), workspace.load(), arguments.turn, clock)
    return 0


if __name__ == "__main__":
    sys.exit(main())
