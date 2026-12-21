"""What every external-track adapter shares: the harness's side of the contract and the two caps."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

TURN_TOKEN_CAP = 150_000
"""Per-turn token cap enforced by the adapter."""
TURN_ITERATION_CAP = 40
"""Tool iterations one turn may take, the same section's step row."""
RESERVE_S = 90.0
"""The most that is kept back from the hard deadline for the floor and the state write."""
RESERVE_FRACTION = 0.2
MIN_TURN_TIMEOUT_S = 30.0

REQUIRED = (
    "MARATHON_PROXY_URL",
    "MARATHON_MCP_URL",
    "MARATHON_TOOL_URL",
    "MARATHON_WORKSPACE",
    "MARATHON_TURN_TIMEOUT_S",
)


class ContractError(RuntimeError):
    """The harness or the agent did not offer what the adapter's contract needs."""


@dataclass(frozen=True)
class Settings:
    """The harness's side of the contract, read once per invocation."""

    proxy_url: str
    mcp_url: str
    tool_url: str
    workspace: Path
    turn_timeout_s: float
    dollar_budget: float | None = None

    @classmethod
    def from_environment(cls, environment: Mapping[str, str] | None = None) -> "Settings":
        values = os.environ if environment is None else environment
        missing = [name for name in REQUIRED if not values.get(name, "").strip()]
        if missing:
            raise ContractError(f"the harness must set {', '.join(missing)}")
        turn_timeout_s = _number(values, "MARATHON_TURN_TIMEOUT_S")
        if turn_timeout_s is None or turn_timeout_s < MIN_TURN_TIMEOUT_S:
            raise ContractError(
                f"MARATHON_TURN_TIMEOUT_S must be a number of at least {MIN_TURN_TIMEOUT_S:g}, "
                f"not {values['MARATHON_TURN_TIMEOUT_S']!r}"
            )
        return cls(
            proxy_url=values["MARATHON_PROXY_URL"].rstrip("/"),
            mcp_url=values["MARATHON_MCP_URL"],
            tool_url=values["MARATHON_TOOL_URL"].rstrip("/"),
            workspace=Path(values["MARATHON_WORKSPACE"]),
            turn_timeout_s=turn_timeout_s,
            dollar_budget=_number(values, "MARATHON_DOLLAR_BUDGET"),
        )

    @property
    def soft_s(self) -> float:
        """When the adapter asks the agent to stop, leaving the reserve before the harness kills it."""
        return self.turn_timeout_s - min(RESERVE_S, self.turn_timeout_s * RESERVE_FRACTION)


def _number(values: Mapping[str, str], name: str) -> float | None:
    raw = values.get(name, "").strip()
    try:
        return float(raw) if raw else None
    except ValueError:
        return None
