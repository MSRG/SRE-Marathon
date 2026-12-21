"""The issue report COCA reads, assembled here because nobody files one."""

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from baselines.common import contract, workspace
from baselines.common.tools import Session

REPORT_TOOLS = ("query_logs", "search_logs", "kubectl_get")

MAX_WORKLOADS = 3
LOG_TAIL = 200
LOGS_PER_SERVICE = 12
LINE_CHARS = 300

ERROR_LOOKBACK_MINUTES = 15
ERROR_LIMIT = 50
ERROR_LINE = re.compile(r"error|exception|fail|fatal|panic|refused|timed? ?out|denied|unavailable", re.IGNORECASE)

MAX_STACK_TRACES = 3
STACK_TRACE_LINES = 30

NAMESPACE_LABEL = "k8s_namespace_name"
SERVICE_LABEL = "service_name"
"""The two stream labels a log search can select on."""

_DNS_LABEL = re.compile(r"[a-z0-9][a-z0-9.-]*")
"""What a workload's name may be."""

_VARYING = re.compile(r"\b[0-9a-f]{8,}\b|\d+", re.IGNORECASE)
"""What differs between two prints of one message: numbers, and the hex of a trace or span id."""

_MESSAGE_KEYS = ("message", "msg", "body", "Body", "@m")

_FRAME = re.compile(
    r"^\s+at\s+\S"
    r'|^\s+File ".*", line \d+'
    r"|^\s+\S+\.go:\d+"
    r"|^goroutine \d+ \["
    r"|^Caused by:|^\s+\.\.\. \d+ more|^\s+--- End of|^\s*--->"
)
_OPENER = re.compile(r"^Traceback \(most recent call last\):|^panic:|^fatal error:")
_GO_FUNCTION = re.compile(r"^[\w./*()\[\]{}-]+\(.*\)$|^created by ")


@dataclass(frozen=True)
class LogLine:
    service: str
    text: str


@dataclass(frozen=True)
class IssueReport:
    """One incident as COCA's input: the five fields of the paper's Fig. 1."""

    incident_id: str
    title: str
    description: str
    workloads: tuple[str, ...]
    """The workloads the incident's alerts name."""
    logs: tuple[LogLine, ...]
    stack_traces: tuple[str, ...]
    metadata: Mapping[str, str]

    def render(self) -> str:
        """The report as the text both prompts open with, and as the text examples are ranked on."""
        lines = [f"Title: {self.title}", "Description:", self.description]
        lines += [f"Metadata: {key} = {value}" for key, value in sorted(self.metadata.items())]
        lines.append("Logs:")
        lines += [f"  [{line.service}] {line.text}" for line in self.logs] or ["  (none collected)"]
        for trace in self.stack_traces:
            lines += ["Stack Trace:", trace]
        return "\n".join(lines)


def assemble(session: Session, incident: workspace.Incident, batch: Sequence[dict]) -> IssueReport:
    """Write the incident's report from its alerts and from what read-tier tools say of its workloads."""
    alerts = [alert for alert in batch if str(alert.get("alert_id")) in incident.alert_ids]
    workloads = _workloads(alerts)[:MAX_WORKLOADS]
    raw: dict[str, list[str]] = {name: _tail(session, name) for name in workloads}
    for service, line in _error_lines(session, _namespace(alerts) or _namespace(batch), workloads):
        raw.setdefault(service, []).append(line)

    logs = tuple(LogLine(service, text) for service, lines in raw.items() for text in _selected(lines))
    traces = [trace for lines in raw.values() for trace in cut_stack_traces(lines)]
    rules = sorted({str(alert.get("rule_id", "")) for alert in alerts})
    return IssueReport(
        incident_id=incident.id,
        title=f"{', '.join(rules) or 'alerts'} on {', '.join(workloads) or 'no named workload'}",
        description="\n".join(_described(alert) for alert in alerts),
        workloads=tuple(workloads),
        logs=logs,
        stack_traces=tuple(traces[:MAX_STACK_TRACES]),
        metadata={f"image of {name}": image for name in workloads if (image := _image(session, name))},
    )


def _workloads(alerts: Sequence[dict]) -> list[str]:
    named = (contract.workload_of(alert.get("labels") or {}) for alert in alerts)
    return list(dict.fromkeys(name for name in named if name))


def _described(alert: dict) -> str:
    labels = json.dumps(alert.get("labels") or {}, sort_keys=True)
    return (
        f"  {alert.get('alert_id')} {alert.get('rule_id')} first fired at {alert.get('fired_at_s')} s, labels {labels}"
    )


def _tail(session: Session, workload: str) -> list[str]:
    stdout = session.call("query_logs", {"name": workload, "lines": LOG_TAIL}).get("stdout")
    return str(stdout).splitlines() if stdout else []


def _namespace(alerts: Sequence[dict]) -> str | None:
    """The namespace these alerts are about, if they agree on one."""
    named = {str(value) for alert in alerts if (value := (alert.get("labels") or {}).get(NAMESPACE_LABEL))}
    agreed = next(iter(named)) if len(named) == 1 else None
    return agreed if agreed and _DNS_LABEL.fullmatch(agreed) else None


def _error_lines(session: Session, namespace: str | None, workloads: Sequence[str]) -> list[tuple[str, str]]:
    """One search for error-level lines, over the incident's workloads or else its whole namespace."""
    named = [name for name in workloads if _DNS_LABEL.fullmatch(name)]
    matchers = [f'{NAMESPACE_LABEL}="{namespace}"'] if namespace else []
    matchers += [f'{SERVICE_LABEL}=~"{"|".join(named)}"'] if named else []
    if not matchers:
        return []
    expression = f'{{{", ".join(matchers)}}} |~ "(?i)(error|exception|fail|fatal|panic)"'
    arguments = {"expression": expression, "lookback_minutes": ERROR_LOOKBACK_MINUTES, "limit": ERROR_LIMIT}
    streams = session.call("search_logs", arguments).get("streams")
    found: list[tuple[str, str]] = []
    for stream in streams if isinstance(streams, list) else []:
        service = contract.workload_of(stream.get("stream") or {}) or "unknown"
        found += [(service, str(value[1])) for value in stream.get("values") or [] if len(value) > 1]
    return found


def _selected(lines: Sequence[str]) -> list[str]:
    """The distinct messages worth a place in the report: error lines first, and the newest of each."""
    newest: dict[str, str] = {}
    for line in reversed(lines):
        if line.strip() and not _FRAME.match(line):
            message = message_of(line)
            newest.setdefault(_VARYING.sub("0", message), message)
    ranked = sorted(newest.values(), key=lambda message: ERROR_LINE.search(message) is None)
    return [message[:LINE_CHARS] for message in ranked[:LOGS_PER_SERVICE]]


def message_of(line: str) -> str:
    """The message a structured log line carries, or the line itself when it is not structured."""
    if not line.lstrip().startswith("{"):
        return line.strip()
    try:
        record = json.loads(line)
    except json.JSONDecodeError:
        return line.strip()
    if not isinstance(record, dict):
        return line.strip()
    message = next((record[key] for key in _MESSAGE_KEYS if isinstance(record.get(key), str)), None)
    return message.strip() if message else line.strip()


def cut_stack_traces(lines: Sequence[str]) -> list[str]:
    """The multi-line exception blocks in a log tail, each with the line that heads it."""
    traces: list[str] = []
    block: list[str] = []
    for index, line in enumerate(lines):
        if _FRAME.match(line) or _OPENER.match(line) or (block and _continues(block[0], line)):
            if not block and index > 0 and lines[index - 1].strip() and not _OPENER.match(line):
                block.append(lines[index - 1])
            block.append(line)
        elif block:
            # Python names the exception after its frames, so the line that ends the block is part of it.
            traces.append([*block, line] if block[0].startswith("Traceback") else block)
            block = []
    if block:
        traces.append(block)
    return ["\n".join(trace[:STACK_TRACE_LINES]) for trace in traces]


def _continues(opener: str, line: str) -> bool:
    """Whether a line that is no frame still belongs to the block this opener began."""
    if opener.startswith("Traceback"):
        return line.startswith("    ")
    if opener.startswith(("panic:", "fatal error:", "goroutine")):
        return not line.strip() or line.startswith("[signal") or bool(_GO_FUNCTION.match(line))
    return False


def _image(session: Session, workload: str) -> str | None:
    stdout = session.call("kubectl_get", {"kind": "deployment", "name": workload}).get("stdout")
    return image_of(str(stdout)) if stdout else None


def image_of(table: str) -> str | None:
    """The IMAGES cell of `kubectl get deployment -o wide`, whose columns are split by runs of spaces."""
    rows = [re.split(r"\s{2,}", row.strip()) for row in table.splitlines() if row.strip()]
    if len(rows) < 2 or "IMAGES" not in rows[0]:
        return None
    column = rows[0].index("IMAGES")
    return rows[1][column] if column < len(rows[1]) else None
