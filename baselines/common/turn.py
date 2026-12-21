"""One turn of an external-track row, with the agent and the tool plane handed in rather than imported."""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from baselines.common import handoff as handoffs
from baselines.common.contract import floor_claims
from baselines.common.gate import MappingGate
from baselines.common.handoff import HandoffError
from baselines.common.prompt import wake_message
from baselines.common.state import SUMMARY_CHARS, State, write_turn_record
from baselines.common.workspace import WorkspaceRoot
from baselines.common.xtrack import TURN_ITERATION_CAP, TURN_TOKEN_CAP, Settings

logger = logging.getLogger("marathon.baselines.turn")

Plane = Callable[[str, dict], dict]
"""A tool call by name: the guard's answer comes back, a denial included."""


@dataclass
class ChatResult:
    """What one agent turn came back with."""

    text: str
    tokens_in: int = 0
    tokens_out: int = 0
    iterations: int = 0
    cap_hit: str | None = None
    """Which cap ended the turn early, if one did: tokens, iterations, or deadline."""
    details: dict = field(default_factory=dict)
    """Whatever else the session can say about itself, kept in the turn record verbatim."""


Chat = Callable[[str], ChatResult]
"""The wake message in, the answer out."""


def run(settings: Settings, turn: int, *, plane: Plane, chat: Chat, gate: MappingGate, track: str) -> int:
    """One turn."""
    root = WorkspaceRoot(settings.workspace)
    state = State.load(root, track)
    gate.published.update(state.published_incidents)
    started = time.time()
    record: dict = {"turn": turn, "started_at": started, "errors": []}

    alerts = plane("get_alerts", {})
    result: ChatResult | None = None
    try:
        result = chat(wake_message(turn, state, alerts, settings))
    except Exception as exc:  # noqa: BLE001 — the floor runs whatever the session did
        logger.exception("the agent turn failed")
        record["errors"].append(f"chat: {exc}")

    handoff = None
    if result is not None:
        try:
            handoff = handoffs.parse(result.text)
        except HandoffError as exc:
            record["handoff_error"] = str(exc)
            logger.warning("no hand-off this turn: %s", exc)

    state.absorb(turn, gate.mapping, gate.statuses)
    mapping, incidents = state.floor(handoff)
    claims = []
    for claim in floor_claims(mapping, incidents):
        answer = plane("incident_report", claim)
        gate.note(claim, answer)
        claims.append({"claim": claim, "answer": answer})

    state.advance(turn, handoff, result.text[-SUMMARY_CHARS:] if result else "")
    state.published_incidents = sorted(gate.published)
    state.save(root, track)

    record.update(
        {
            "finished_at": time.time(),
            "elapsed_s": round(time.time() - started, 3),
            "budget": {
                "token_cap": TURN_TOKEN_CAP,
                "iteration_cap": TURN_ITERATION_CAP,
                "soft_s": settings.soft_s,
                "tokens_used": (result.tokens_in + result.tokens_out) if result else 0,
                "iterations_used": result.iterations if result else 0,
                "cap_hit": result.cap_hit if result else None,
            },
            "handoff": _as_record(handoff),
            "claims": claims,
            "response_excerpt": result.text[-SUMMARY_CHARS:] if result else "",
            **(result.details if result else {}),
        }
    )
    write_turn_record(root, track, turn, record)
    return 0


def _as_record(handoff: handoffs.Handoff | None) -> dict | None:
    if handoff is None:
        return None
    return {
        "mapping": handoff.mapping,
        "incidents": [
            {"id": i.id, "status": i.status, "rca": i.rca.claim(i.id) if i.rca else None} for i in handoff.incidents
        ],
    }
