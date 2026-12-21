"""The one ordering rule the adapter enforces: a repair waits for its mapping."""

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from baselines.common.tools import MUTATING_TIERS

INCIDENT_ARGUMENT = "incident_id"
GATE_FILE_ENV = "MARATHON_GATE_FILE"
"""Where a gate inside an agent-launched process reads its state at start and writes it after every accepted claim, so the adapter that launched the agent can seed it and read it back."""
LOG_FILE_ENV = "MARATHON_SHIM_LOG"
"""Where that process appends one JSON line per call: the name, the arguments, the answer or the hold."""


@dataclass
class MappingGate:
    published: set[str] = field(default_factory=set)
    """Every incident id named in a mapping the guard has accepted this run."""
    mapping: dict[str, list[str]] = field(default_factory=dict)
    """The last mapping the guard accepted, as the agent published it."""
    statuses: dict[str, str] = field(default_factory=dict)
    """The last status the guard accepted for each incident."""

    def note(self, claim: Mapping, answer: Mapping) -> None:
        """Learn from a published claim and the guard's answer to it."""
        if answer.get("result") != "ok":
            return
        if claim.get("kind") == "mapping":
            self.mapping = {str(key): [str(a) for a in alerts] for key, alerts in claim.get("mapping", {}).items()}
            self.published.update(self.mapping)
        elif claim.get("kind") == "status":
            self.statuses[str(claim.get("incident_id"))] = str(claim.get("status"))

    def decide(self, tier: str, arguments: Mapping) -> str | None:
        """Why this call must wait, or None when it may go."""
        if tier not in MUTATING_TIERS:
            return None
        if not self.published:
            return (
                "no mapping has been published yet: publish your alert-to-incident mapping through "
                "incident_report first, then retry this action citing the incident it is for"
            )
        cited = arguments.get(INCIDENT_ARGUMENT)
        if tier == "guarded" and str(cited or "") not in self.published:
            return (
                f"incident {cited!r} is not in any published mapping: publish a mapping that names it "
                "through incident_report, then retry"
            )
        return None

    @classmethod
    def load(cls, path: Path) -> "MappingGate":
        """The gate as a file left it."""
        gate = cls()
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            gate.published.update(str(i) for i in data.get("published", []))
            gate.mapping = {str(k): [str(a) for a in v] for k, v in data.get("mapping", {}).items()}
            gate.statuses = {str(k): str(v) for k, v in data.get("statuses", {}).items()}
        return gate

    def save(self, path: Path) -> None:
        state = {"published": sorted(self.published), "mapping": self.mapping, "statuses": self.statuses}
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
        os.replace(temporary, path)
