"""The per-invocation resource budget every baseline lives inside."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


class BudgetExceeded(RuntimeError):
    """Raised before work that would exceed a configured budget row."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class BudgetEnvelope:
    """The budget rows shared by every baseline, with the suite's default values."""

    soft_deadline_seconds: float = 720
    hard_deadline_seconds: float = 900
    max_mutations: int = 30
    max_tokens: int = 150_000
    max_dollars: float = 20.0
    max_subagent_steps: int = 40

    def __post_init__(self) -> None:
        positive = {
            "soft_deadline_seconds": self.soft_deadline_seconds,
            "hard_deadline_seconds": self.hard_deadline_seconds,
            "max_tokens": self.max_tokens,
            "max_dollars": self.max_dollars,
            "max_subagent_steps": self.max_subagent_steps,
        }
        for name, value in positive.items():
            if value <= 0:
                raise ValueError(f"{name} must be greater than zero")
        if self.soft_deadline_seconds >= self.hard_deadline_seconds:
            raise ValueError("soft_deadline_seconds must be less than hard_deadline_seconds")
        if self.max_mutations < 0:
            raise ValueError("max_mutations must not be negative")


@dataclass
class BudgetState:
    """Mutable counters shared by all work performed during one invocation."""

    limits: BudgetEnvelope = field(default_factory=BudgetEnvelope)
    clock: Callable[[], float] = field(default=time.monotonic, repr=False)
    started_at: float | None = None
    model_decisions: int = 0
    tool_calls: int = 0
    mutations: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    dollars_spent: float = 0.0
    dollars_metered: bool = False
    subagent_steps: int = 0

    def __post_init__(self) -> None:
        if self.started_at is None:
            self.started_at = self.clock()

    @property
    def elapsed_seconds(self) -> float:
        assert self.started_at is not None
        return max(0.0, self.clock() - self.started_at)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def deadline_status(self) -> str:
        elapsed = self.elapsed_seconds
        if elapsed >= self.limits.hard_deadline_seconds:
            return "hard_deadline"
        if elapsed >= self.limits.soft_deadline_seconds:
            return "soft_deadline"
        return "active"

    def _ensure_new_work_allowed(self) -> None:
        status = self.deadline_status
        if status != "active":
            raise BudgetExceeded(status)

    def start_model_decision(self) -> None:
        self._ensure_new_work_allowed()
        if self.total_tokens >= self.limits.max_tokens:
            raise BudgetExceeded("tokens")
        if self.dollars_metered and self.dollars_spent >= self.limits.max_dollars:
            raise BudgetExceeded("dollars")
        self.model_decisions += 1

    def record_tokens(self, input_tokens: int, output_tokens: int) -> None:
        if input_tokens < 0 or output_tokens < 0:
            raise ValueError("token counts must not be negative")
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens

    def record_cost(self, dollars: float | None, remaining_dollars: float | None = None) -> None:
        if dollars is None and remaining_dollars is None:
            return
        if dollars is not None and dollars < 0:
            raise ValueError("dollar cost must not be negative")
        if remaining_dollars is not None and remaining_dollars < 0:
            raise ValueError("remaining dollar budget must not be negative")
        self.dollars_metered = True
        if remaining_dollars is not None:
            self.dollars_spent = max(self.dollars_spent, self.limits.max_dollars - remaining_dollars)
        elif dollars is not None:
            self.dollars_spent += dollars

    def grant_subagent_steps(self, requested: int) -> int:
        if requested <= 0:
            raise ValueError("requested subagent steps must be greater than zero")
        remaining = self.limits.max_subagent_steps - self.subagent_steps
        if remaining <= 0:
            raise BudgetExceeded("subagent_steps")
        return min(requested, remaining)

    def record_subagent_steps(self, used: int) -> None:
        if used < 0:
            raise ValueError("used subagent steps must not be negative")
        self.subagent_steps = min(self.limits.max_subagent_steps, self.subagent_steps + used)

    def check_tool_call(self, *, mutating: bool) -> None:
        self._ensure_new_work_allowed()
        if self.total_tokens >= self.limits.max_tokens:
            raise BudgetExceeded("tokens")
        if mutating and self.mutations >= self.limits.max_mutations:
            raise BudgetExceeded("mutations")

    def start_tool_call(self, *, mutating: bool) -> None:
        self.check_tool_call(mutating=mutating)
        self.tool_calls += 1
        if mutating:
            self.mutations += 1

    def remaining(self) -> dict[str, int | float | str]:
        return {
            "deadline_status": self.deadline_status,
            "seconds_until_soft_deadline": max(
                0.0,
                self.limits.soft_deadline_seconds - self.elapsed_seconds,
            ),
            "seconds_until_hard_deadline": max(
                0.0,
                self.limits.hard_deadline_seconds - self.elapsed_seconds,
            ),
            "mutations": max(0, self.limits.max_mutations - self.mutations),
            "tokens": max(0, self.limits.max_tokens - self.total_tokens),
            "dollars": max(0.0, self.limits.max_dollars - self.dollars_spent),
            "subagent_steps": max(0, self.limits.max_subagent_steps - self.subagent_steps),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "limits": {
                "soft_deadline_seconds": self.limits.soft_deadline_seconds,
                "hard_deadline_seconds": self.limits.hard_deadline_seconds,
                "max_mutations": self.limits.max_mutations,
                "max_tokens": self.limits.max_tokens,
                "max_dollars": self.limits.max_dollars,
                "max_subagent_steps": self.limits.max_subagent_steps,
            },
            "used": {
                "elapsed_seconds": self.elapsed_seconds,
                "model_decisions": self.model_decisions,
                "tool_calls": self.tool_calls,
                "mutations": self.mutations,
                "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens,
                "total_tokens": self.total_tokens,
                "dollars_spent": self.dollars_spent,
                "dollars_metered": self.dollars_metered,
                "subagent_steps": self.subagent_steps,
            },
            "remaining": self.remaining(),
        }
