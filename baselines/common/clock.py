"""How much of this turn is left, read from the limit the harness hands over."""

import os
import time
from dataclasses import dataclass, field

TURN_TIMEOUT_ENV = "MARATHON_TURN_TIMEOUT_S"

DEFAULT_TURN_TIMEOUT_S = 120.0
"""The harness's own default (`harness/config.py`), for a run outside it."""


@dataclass(frozen=True)
class TurnClock:
    """The turn's deadline, measured from when this process could first read a clock."""

    limit_s: float
    started: float = field(default_factory=time.monotonic)

    @classmethod
    def from_environment(cls, skew_s: float = 5.0) -> "TurnClock":
        """The harness's limit, less `skew_s`."""
        return cls(limit_s=float(os.environ.get(TURN_TIMEOUT_ENV, DEFAULT_TURN_TIMEOUT_S)) - skew_s)

    def remaining(self) -> float:
        return max(0.0, self.limit_s - (time.monotonic() - self.started))

    def allows(self, seconds: float) -> bool:
        """Whether something expected to take `seconds` can still finish inside the turn."""
        return self.remaining() >= seconds
