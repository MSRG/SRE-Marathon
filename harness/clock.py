"""Provide a shared monotonic clock for run records."""

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime


@dataclass(frozen=True)
class EpisodeClock:
    """Elapsed seconds since the episode epoch, and the wall-clock instant that epoch was."""

    epoch_unix: float
    """The wall clock when the episode started."""

    monotonic_epoch: float = field(default_factory=time.monotonic)
    """The monotonic reading taken at the same instant."""

    @classmethod
    def starting_now(cls) -> "EpisodeClock":
        return cls(epoch_unix=time.time())

    def now_s(self) -> float:
        """Seconds since the epoch."""
        return time.monotonic() - self.monotonic_epoch

    def unix_at(self, offset_s: float) -> float:
        """The unix timestamp ``offset_s`` into the episode, for querying Prometheus."""
        return self.epoch_unix + offset_s

    @property
    def epoch_iso(self) -> str:
        """The epoch as the manifest records it."""
        return datetime.fromtimestamp(self.epoch_unix, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
