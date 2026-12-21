"""Keep-independent interface for alert correlation and repair dispatch."""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class KeepIncident:
    """Keep running number and associated harness alert IDs."""

    number: int
    alert_ids: list[str]


class Correlator(Protocol):
    """What the driver may ask of Keep, and nothing else it may reach."""

    def ingest(self, events: list[dict]) -> None:
        """Process alerts synchronously; an empty worker context disables queue retries."""

    def incidents(self) -> list[KeepIncident]:
        """Return visible incidents in creation order with their harness alert IDs."""

    def dispatch(self, tool: str, arguments: dict, incident_id: str) -> dict:
        """Execute the repair workflow and return the tool server response or an error."""
