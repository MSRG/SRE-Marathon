"""In-process Keep adapter; configure its environment before importing Keep dependencies."""

import hashlib
import json
import logging
import os
import urllib.parse
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import yaml

from baselines.common.workspace import WorkspaceRoot
from baselines.keep_agent import rules as rules_mod
from baselines.keep_agent.correlator import KeepIncident

logger = logging.getLogger("marathon.baselines.keep_agent.engine")

KEEP_DIRECTORY = "keep"

DATABASE_FILE = "keep.db"
PROVIDERS_CACHE_FILE = "providers_cache.json"
WORKFLOW_FILE = Path(__file__).with_name("repair.yaml")

PROVIDER_TYPE = "prometheus"
"""Preserves alert fingerprints and exposes labels to CEL rules."""

TRIGGERED_BY = "marathon"

QUIET_ENVIRONMENT = {
    "AUTH_TYPE": "noauth",
    "POSTHOG_DISABLED": "true",
    "SECRET_MANAGER_TYPE": "DB",
    "SCHEDULER": "false",
    "CONSUMER": "false",
    "KEEP_OTEL_ENABLED": "false",
    "KEEP_METRICS": "false",
    "PUSHER_DISABLED": "true",
    "WORKFLOWS_INTERVAL_ENABLED": "false",
    "KEEP_PULL_DATA_ENABLED": "false",
    "PROVISION_RESOURCES": "false",
}
"""Disable background services and telemetry before importing Keep."""

_MAX_EXECUTION_NUMBER = 2**31 - 1
"""Keep stores execution numbers in a signed 32-bit column."""


class KeepUnavailable(RuntimeError):
    """Keep could not be imported here: the drop is absent, or this is not the agent image."""


@dataclass(frozen=True)
class _Bindings:
    """The handles into Keep this module uses, bound once the environment is set."""

    engine: object
    session_class: type
    select: Callable[..., object]
    tenant_class: type
    incident_class: type
    link_class: type
    null_deleted_at: object
    tenant_id: str
    create_rule: Callable[..., object]
    get_rules: Callable[[str], Sequence[object]]
    process_event: Callable[..., object]
    create_workflow_execution: Callable[..., str]
    workflow_store_class: type
    workflow_manager_class: type


def _bind() -> _Bindings:
    try:
        from keep.api.core import db as keep_db
        from keep.api.core import db_on_start  # noqa: F401  registers every table on the metadata
        from keep.api.core.dependencies import SINGLE_TENANT_UUID
        from keep.api.models.db.alert import LastAlertToIncident
        from keep.api.models.db.helpers import NULL_FOR_DELETED_AT
        from keep.api.models.db.incident import Incident
        from keep.api.models.db.tenant import Tenant
        from keep.api.tasks.process_event_task import process_event
        from keep.workflowmanager.workflowmanager import WorkflowManager
        from keep.workflowmanager.workflowstore import WorkflowStore
        from sqlmodel import Session, select
    except ImportError as exc:
        raise KeepUnavailable(
            f"Keep is not importable here ({exc}); the Keep rows run only in marathon-agent-keep"
        ) from exc
    return _Bindings(
        engine=keep_db.engine,
        session_class=Session,
        select=select,
        tenant_class=Tenant,
        incident_class=Incident,
        link_class=LastAlertToIncident,
        null_deleted_at=NULL_FOR_DELETED_AT,
        tenant_id=SINGLE_TENANT_UUID,
        create_rule=keep_db.create_rule,
        get_rules=keep_db.get_rules,
        process_event=process_event,
        create_workflow_execution=keep_db.create_workflow_execution,
        workflow_store_class=WorkflowStore,
        workflow_manager_class=WorkflowManager,
    )


class KeepCorrelator:
    """Keep as the driver's correlator: one tenant, one rule set, one workflow, one SQLite file."""

    def __init__(self, keep: _Bindings, tool_url: str, workflow: dict) -> None:
        self._keep = keep
        self._tool_url = tool_url.rstrip("/")
        self._workflow = workflow

    @classmethod
    def open(cls, workspace: WorkspaceRoot, tool_url: str) -> "KeepCorrelator":
        """Initialize persistent Keep state, then load the repair workflow."""
        directory = workspace.directory(KEEP_DIRECTORY, create=True)
        cache = directory.file(PROVIDERS_CACHE_FILE)
        if not cache.exists():
            # Avoid discovering providers by importing every provider SDK.
            directory.atomic_write_text(PROVIDERS_CACHE_FILE, "[]\n")
        os.environ.update(
            {
                **QUIET_ENVIRONMENT,
                "DATABASE_CONNECTION_STRING": f"sqlite:///{directory.file(DATABASE_FILE)}",
                "PROVIDERS_CACHE_FILE": str(cache),
            }
        )
        keep = _bind()
        _bootstrap(keep)
        workflow = yaml.safe_load(WORKFLOW_FILE.read_text(encoding="utf-8"))
        return cls(keep, tool_url, workflow)

    def ingest(self, events: list[dict]) -> None:
        """Process alerts synchronously; an empty worker context disables queue retries."""
        if not events:
            return
        self._keep.process_event(
            {},
            tenant_id=self._keep.tenant_id,
            provider_type=PROVIDER_TYPE,
            provider_id=None,
            fingerprint=None,
            api_key_name=None,
            trace_id=None,
            event=list(events),
            notify_client=False,
        )

    def incidents(self) -> list[KeepIncident]:
        """Return visible incidents in creation order with their harness alert IDs."""
        keep = self._keep
        incident, link = keep.incident_class, keep.link_class
        with keep.session_class(keep.engine) as session:
            rows = session.exec(
                keep.select(incident)
                .where(incident.tenant_id == keep.tenant_id, incident.is_visible.is_(True))
                .order_by(incident.creation_time, incident.running_number)
            ).all()
            found = []
            for row in rows:
                fingerprints = session.exec(
                    keep.select(link.fingerprint).where(
                        link.tenant_id == keep.tenant_id,
                        link.incident_id == row.id,
                        link.deleted_at == keep.null_deleted_at,
                    )
                ).all()
                found.append(
                    KeepIncident(number=int(row.running_number), alert_ids=sorted(str(f) for f in fingerprints))
                )
        return found

    def dispatch(self, tool: str, arguments: dict, incident_id: str | None) -> dict:
        """Execute the repair workflow and return the tool server response or an error."""
        keep = self._keep
        body: dict = {"arguments": dict(arguments)}
        if incident_id:
            body["incident_id"] = incident_id
        workflow = keep.workflow_store_class().get_workflow_from_dict(keep.tenant_id, self._workflow)
        workflow.context_manager.set_inputs({"url": f"{self._tool_url}/tool/{urllib.parse.quote(tool, safe='')}"})
        action = workflow.workflow_actions[0]
        # Bytes bypass Keep templating, preserving patches containing mustache or HTML syntax.
        action.provider_parameters = {
            **action.provider_parameters,
            "data": json.dumps(body).encode(),
            "headers": {"Content-Type": "application/json"},
        }
        execution_id = str(uuid.uuid4())
        keep.create_workflow_execution(
            workflow_id=workflow.workflow_id,
            workflow_revision=1,
            tenant_id=keep.tenant_id,
            triggered_by=TRIGGERED_BY,
            execution_id=execution_id,
            event_type="manual",
            execution_number=int(hashlib.sha256(execution_id.encode()).hexdigest(), 16) % _MAX_EXECUTION_NUMBER,
        )
        manager = keep.workflow_manager_class.get_instance()
        # Use the synchronous API to avoid starting a scheduler thread.
        errors, _ = manager._run_workflow(workflow, execution_id)
        results = manager._get_workflow_results(workflow).get(action.name) or []
        answer = results[-1].get("body") if results and isinstance(results[-1], dict) else None
        if isinstance(answer, dict):
            return answer
        problem = "; ".join(str(error) for error in errors if error) or str(answer)
        logger.warning("the repair workflow did not reach the tool server: %s", problem)
        return {"result": "error", "error": problem}


def _bootstrap(keep: _Bindings) -> None:
    """Create Keep's schema, its single tenant, and the rule set — each only if absent."""
    from sqlmodel import SQLModel

    SQLModel.metadata.create_all(keep.engine)
    with keep.session_class(keep.engine) as session:
        if session.get(keep.tenant_class, keep.tenant_id) is None:
            session.add(keep.tenant_class(id=keep.tenant_id, name=TRIGGERED_BY))
            session.commit()
    existing = {rule.name for rule in keep.get_rules(keep.tenant_id)}
    for rule in rules_mod.RULES:
        if rule.name in existing:
            continue
        keep.create_rule(
            tenant_id=keep.tenant_id,
            name=rule.name,
            timeframe=rules_mod.TIMEFRAME_S,
            timeunit="seconds",
            definition={"sql": "N/A", "params": {}},
            definition_cel=rule.cel,
            created_by=TRIGGERED_BY,
            grouping_criteria=list(rule.grouping_criteria),
        )
        logger.info("created Keep rule %s: %s", rule.name, rule.cel)
