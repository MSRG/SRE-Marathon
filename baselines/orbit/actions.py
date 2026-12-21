"""Crash-safe mutation action IDs and ledger transitions."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from copy import deepcopy
from datetime import UTC, datetime

from baselines.orbit.schemas import JsonObject, ToolDecision
from baselines.orbit.workspace import Workspace

ACTION_STATUSES = {"started", "succeeded", "failed", "ambiguous", "rejected"}


class DuplicateActionError(RuntimeError):
    """Raised when a durable mutation action has already been recorded."""

    def __init__(self, action_id: str, status: str):
        super().__init__(f"mutation action {action_id} already exists with status {status}")
        self.action_id = action_id
        self.status = status


def stable_action_id(decision: ToolDecision) -> str:
    if decision.incident_id is None:
        raise ValueError("a mutation action requires an incident_id")
    payload = {
        "incident_id": decision.incident_id,
        "tool": decision.tool,
        "arguments": decision.arguments,
        "expected_effect": decision.expected_effect,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


class MutationActionLedger:
    """Persist mutation lifecycle transitions in the workspace ledger."""

    def __init__(self, workspace: Workspace, now: Callable[[], datetime] | None = None):
        self.workspace = workspace
        self.now = now or (lambda: datetime.now(UTC))

    def recover_incomplete(self) -> tuple[str, ...]:
        ledger = self.workspace.load_ledger()
        actions = self._actions(ledger)
        recovered: list[str] = []
        for action_id, action in actions.items():
            if action.get("status") == "started":
                action["status"] = "ambiguous"
                action["finished_at"] = self._timestamp()
                action["error"] = "process restarted before the mutation result was durably recorded"
                recovered.append(action_id)
        if recovered:
            self.workspace.save_ledger(ledger)
        return tuple(recovered)

    def reserve(self, decision: ToolDecision) -> str:
        action_id = stable_action_id(decision)
        ledger = self.workspace.load_ledger()
        actions = self._actions(ledger)
        existing = actions.get(action_id)
        if existing is not None:
            raise DuplicateActionError(action_id, str(existing.get("status", "unknown")))
        actions[action_id] = {
            "status": "started",
            "incident_id": decision.incident_id,
            "tool": decision.tool,
            "arguments": deepcopy(decision.arguments),
            "expected_effect": decision.expected_effect,
            "check_after": deepcopy(decision.check_after),
            "started_at": self._timestamp(),
            "finished_at": None,
        }
        self.workspace.save_ledger(ledger)
        return action_id

    def complete(self, action_id: str, status: str, *, error: str | None = None) -> None:
        if status not in ACTION_STATUSES - {"started"}:
            raise ValueError(f"invalid terminal action status: {status}")
        ledger = self.workspace.load_ledger()
        actions = self._actions(ledger)
        action = actions.get(action_id)
        if action is None:
            raise KeyError(f"unknown mutation action {action_id}")
        action["status"] = status
        action["finished_at"] = self._timestamp()
        if error is not None:
            action["error"] = error
        self.workspace.save_ledger(ledger)

    def get(self, action_id: str) -> JsonObject | None:
        action = self._actions(self.workspace.load_ledger()).get(action_id)
        return deepcopy(action) if action is not None else None

    @staticmethod
    def _actions(ledger: JsonObject) -> dict[str, JsonObject]:
        actions = ledger.setdefault("actions", {})
        if not isinstance(actions, dict):
            raise ValueError("ledger actions must be an object")
        for action_id, action in actions.items():
            if not isinstance(action_id, str) or not isinstance(action, dict):
                raise ValueError("ledger actions must map string IDs to objects")
        return actions

    def _timestamp(self) -> str:
        return self.now().astimezone(UTC).isoformat()
