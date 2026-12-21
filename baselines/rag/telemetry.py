"""What RAG retrieves: the telemetry its alerts point at, ranked for the one inference it makes."""

import json
import logging
import time
from dataclasses import dataclass

from baselines.common.contract import workload_of
from baselines.common.tools import Session
from baselines.rag.bm25 import Index

logger = logging.getLogger("marathon.baselines.rag.telemetry")

TELEMETRY_TOOLS = ("get_topology", "query_logs", "query_traces", "kubectl_list")
"""The read-tier tools RAG's retrieval is allowed to call, and the only ones `gather` calls."""

MAX_TARGETS = 5
"""How many distinct services to pull telemetry for."""

RETRIEVAL_DEADLINE_S = 45.0
"""How long retrieval may spend before it stops and hands the model what it has."""

SNIPPETS = 5
SNIPPET_CHARS = 1200


@dataclass(frozen=True)
class Snippet:
    """One retrievable piece of telemetry: which tool produced it, and what it said."""

    source: str
    text: str


def gather(session: Session, alerts: dict, deadline_s: float = RETRIEVAL_DEADLINE_S) -> list[Snippet]:
    """Pull the telemetry the alerts point at, as retrievable snippets, over read tools only."""
    started = time.monotonic()
    snippets = [Snippet("get_topology", _text(session.call("get_topology")))]
    for target in _targets(alerts):
        if time.monotonic() - started >= deadline_s:
            logger.info("retrieval stopped at its deadline with %d snippet(s)", len(snippets))
            break
        answer = session.call("query_logs", {"name": target})
        snippets.append(Snippet(f"query_logs:{target}", _text(answer)))
        if "PodInitializing" in str(answer.get("error", "")):
            snippets.extend(_init_logs(session, target, started + deadline_s))
        snippets.append(Snippet(f"query_traces:{target}", _text(session.call("query_traces", {"service": target}))))
    return snippets


def _init_logs(session: Session, target: str, deadline: float) -> list[Snippet]:
    """Bounded follow-up for initialization failures, shared by RAG and Keep.

    Use the observed Deployment selector, never assume its metadata labels are Pod labels.
    Return the original failure plus discovery/log evidence; no repair or model loop is added.
    """
    snippets: list[Snippet] = []

    def call(tool: str, args: dict) -> dict:
        if time.monotonic() >= deadline:
            return {}
        answer = session.call(tool, args)
        snippets.append(Snippet(f"{tool}:{target}:{json.dumps(args, sort_keys=True)}", _text(answer)))
        return answer

    deployments = call("kubectl_list", {"kind": "deployment", "limit": 100})
    deployment = next((d for d in deployments.get("items", []) if d.get("name") == target), None)
    if not deployment:
        return snippets
    selector = deployment.get("selector") or {}
    labels = selector.get("matchLabels") or {}
    # Do not broaden a selector containing expressions or missing matchLabels.
    if not labels or selector.get("matchExpressions"):
        return snippets
    pods = call(
        "kubectl_list",
        {
            "kind": "pod",
            "label_selector": ",".join(f"{key}={value}" for key, value in sorted(labels.items())),
            "limit": 20,
        },
    )
    reads = 0
    for pod in pods.get("items", []):
        if pod.get("deletion_timestamp"):
            continue
        for status in pod.get("status", {}).get("initContainerStatuses", []):
            state = status.get("state", {})
            terminated = state.get("terminated", {})
            failed = "waiting" in state or ("terminated" in state and terminated.get("exitCode", 0) != 0)
            if not failed or status.get("name") not in pod.get("init_containers", []):
                continue
            args = {"kind": "pod", "name": pod["name"], "container": status["name"], "lines": 100}
            call("query_logs", args)
            reads += 1
            if reads >= 2 or time.monotonic() >= deadline:
                return snippets
    return snippets


def retrieve(snippets: list[Snippet], query: str, limit: int = SNIPPETS) -> list[Snippet]:
    """The snippets most relevant to the alerts, by BM25."""
    if not snippets or not query:
        return snippets[:limit]
    ranked = Index.build([snippet.text for snippet in snippets]).rank(query, limit)
    return [snippets[position] for position, _score in ranked] or snippets[:limit]


def context_block(snippets: list[Snippet]) -> str:
    """The retrieved telemetry, as the text that goes in front of the model."""
    if not snippets:
        return ""
    lines = ["Telemetry retrieved for these alerts. It may or may not be relevant:"]
    for snippet in snippets:
        lines.append(f"--- {snippet.source}\n{snippet.text}")
    return "\n".join(lines)


def query(alerts: dict) -> str:
    """The alerts as the words to look up: each rule id and each label value, the alert id left out."""
    words: list[str] = []
    for alert in alerts.get("alerts", []):
        words.append(str(alert.get("rule_id", "")))
        words += [str(value) for value in (alert.get("labels") or {}).values()]
    return " ".join(word for word in words if word)


def _targets(alerts: dict) -> list[str]:
    """The services to retrieve for: the most recently alerting first, at most `MAX_TARGETS`."""
    seen: list[str] = []
    for alert in reversed(alerts.get("alerts", [])):
        workload = workload_of(alert.get("labels") or {})
        if workload and workload not in seen:
            seen.append(workload)
        if len(seen) == MAX_TARGETS:
            break
    return seen


def _text(answer: dict) -> str:
    """One tool answer as the snippet it becomes — truncated here, where it is built."""
    return json.dumps(answer, sort_keys=True)[:SNIPPET_CHARS]
