"""What an adapter carries from one tick to the next, and the record it leaves of each turn."""

import logging
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path

from baselines.common.contract import FloorIncident
from baselines.common.handoff import Handoff
from baselines.common.workspace import WorkspaceDataError, WorkspaceRoot

logger = logging.getLogger("marathon.baselines.state")

SCHEMA = "xtrack-state/1"
STATE_FILE = "state.json"
TURNS_DIR = "turns"
SUMMARY_CHARS = 1500


@dataclass
class IncidentState:
    """One incident as the agent last described it."""

    id: str
    status: str
    rca: dict | None
    since_turn: int


@dataclass
class State:
    last_turn: int = 0
    mapping: dict[str, list[str]] = field(default_factory=dict)
    incidents: list[IncidentState] = field(default_factory=list)
    published_incidents: list[str] = field(default_factory=list)
    """Incident ids the guard has seen in an accepted mapping, so the gate survives the tick boundary."""
    last_summary: str = ""

    @classmethod
    def load(cls, root: WorkspaceRoot, track: str) -> "State":
        """Last turn's state, or an empty one on the first turn or after a corrupt write."""
        path = root.file(f"{track}/{STATE_FILE}")
        if not path.exists():
            return cls()
        try:
            raw = root.read_json(path)
        except WorkspaceDataError as exc:
            # The same trade ReAct makes: losing the carried state costs the agent its memory of earlier turns; refusing to start would cost it this turn as well.
            logger.warning("the state could not be read, starting fresh: %s", exc)
            return cls()
        raw.pop("schema", None)
        incidents = [IncidentState(**entry) for entry in raw.pop("incidents", [])]
        return cls(incidents=incidents, **raw)

    def save(self, root: WorkspaceRoot, track: str) -> None:
        root.directory(track, create=True)
        root.atomic_write_json(f"{track}/{STATE_FILE}", {"schema": SCHEMA, **asdict(self)})

    def advance(self, turn: int, handoff: Handoff | None, summary: str) -> None:
        """Take this turn's hand-off on board."""
        self.last_turn = turn
        self.last_summary = summary[:SUMMARY_CHARS]
        if handoff is None:
            return
        previous = {incident.id: incident for incident in self.incidents}
        self.mapping = {incident: list(alerts) for incident, alerts in handoff.mapping.items()}
        self.incidents = [
            IncidentState(
                id=entry.id,
                status=entry.status,
                rca=entry.rca.claim(entry.id)
                if entry.rca
                else (previous[entry.id].rca if entry.id in previous else None),
                since_turn=previous[entry.id].since_turn if entry.id in previous else turn,
            )
            for entry in handoff.incidents
        ]

    def absorb(self, turn: int, mapping: dict[str, list[str]], statuses: dict[str, str]) -> None:
        """Carry forward mid-turn publications so interrupted turns retain their latest mapping."""
        if not mapping:
            return
        previous = {incident.id: incident for incident in self.incidents}
        self.mapping = {incident: list(alerts) for incident, alerts in mapping.items()}
        self.incidents = [
            IncidentState(
                id=incident,
                status=statuses.get(incident, previous[incident].status if incident in previous else "open"),
                rca=previous[incident].rca if incident in previous else None,
                since_turn=previous[incident].since_turn if incident in previous else turn,
            )
            for incident in mapping
        ]

    def floor(self, handoff: Handoff | None) -> tuple[dict[str, list[str]], list[FloorIncident]]:
        """What this turn publishes: the hand-off if there is one, else the agent's last statement."""
        if handoff is None:
            return dict(self.mapping), [FloorIncident(id=i.id, status=i.status) for i in self.incidents]
        incidents = [
            FloorIncident(id=i.id, status=i.status, rca=i.rca.claim(i.id) if i.rca else None) for i in handoff.incidents
        ]
        return dict(handoff.mapping), incidents


def write_turn_record(root: WorkspaceRoot, track: str, turn: int, record: Mapping[str, object]) -> Path:
    """One file per turn, so a reader can see what the adapter saw, did, and published."""
    root.directory(track, create=True).directory(TURNS_DIR, create=True)
    path = f"{track}/{TURNS_DIR}/{turn:04d}.json"
    root.atomic_write_json(path, record)
    return root.file(path)
