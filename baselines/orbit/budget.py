"""ORBIT's budget policy over the suite's shared envelope."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from baselines.common import budget as common
from baselines.common.budget import BudgetExceeded


@dataclass(frozen=True)
class BudgetLimits(common.BudgetEnvelope):
    """The shared envelope plus ORBIT's own caps on its loop."""

    max_model_decisions: int = 10
    max_tool_calls: int = 100

    def __post_init__(self) -> None:
        super().__post_init__()
        for name, value in {
            "max_model_decisions": self.max_model_decisions,
            "max_tool_calls": self.max_tool_calls,
        }.items():
            if value <= 0:
                raise ValueError(f"{name} must be greater than zero")


@dataclass
class BudgetState(common.BudgetState):
    """The shared counters, checked against ORBIT's caps and its degradation ladder too."""

    limits: BudgetLimits = field(default_factory=BudgetLimits)

    @property
    def degradation_mode(self) -> str:
        if not self.dollars_metered:
            return "full"
        fraction = max(0.0, self.limits.max_dollars - self.dollars_spent) / self.limits.max_dollars
        if fraction >= 0.25:
            return "full"
        if fraction >= 0.10:
            return "no_patch_or_subagent"
        if fraction > 0:
            return "triage_only"
        return "reflex_only"

    def start_model_decision(self) -> None:
        self._ensure_new_work_allowed()
        if self.model_decisions >= self.limits.max_model_decisions:
            raise BudgetExceeded("model_decisions")
        super().start_model_decision()

    def grant_subagent_steps(self, requested: int) -> int:
        if requested <= 0:
            raise ValueError("requested subagent steps must be greater than zero")
        if self.degradation_mode != "full":
            raise BudgetExceeded("subagent_disabled")
        return super().grant_subagent_steps(requested)

    def check_tool_call(self, *, mutating: bool) -> None:
        super().check_tool_call(mutating=mutating)
        if self.tool_calls >= self.limits.max_tool_calls:
            raise BudgetExceeded("tool_calls")
        if mutating and self.degradation_mode in {"triage_only", "reflex_only"}:
            raise BudgetExceeded(self.degradation_mode)

    def remaining(self) -> dict[str, int | float | str]:
        rows = super().remaining()
        rows["model_decisions"] = max(0, self.limits.max_model_decisions - self.model_decisions)
        rows["tool_calls"] = max(0, self.limits.max_tool_calls - self.tool_calls)
        rows["degradation_mode"] = self.degradation_mode
        return rows

    def to_dict(self) -> dict[str, Any]:
        data = super().to_dict()
        data["limits"]["max_model_decisions"] = self.limits.max_model_decisions
        data["limits"]["max_tool_calls"] = self.limits.max_tool_calls
        return data
