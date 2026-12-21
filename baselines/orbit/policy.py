"""Which tool calls ORBIT treats as repairs, and the refusals that follow from that."""

from __future__ import annotations

from dataclasses import dataclass

from baselines.orbit.schemas import ToolDecision
from baselines.orbit.tools import TOOL_ROUTES

REPAIR_TOOLS = frozenset(route.name for route in TOOL_ROUTES if route.repairs)
"""Which tools change the system, taken from the roster rather than guessed at from a command."""


class PolicyViolation(RuntimeError):
    """Raised when ORBIT will not carry out a decision it otherwise understands."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class PolicyCheck:
    mutating: bool


class PolicyGuard:
    """Classify one decision as a repair or not."""

    def check(self, decision: ToolDecision) -> PolicyCheck:
        return PolicyCheck(mutating=decision.tool in REPAIR_TOOLS)
