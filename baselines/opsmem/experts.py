"""What an OpsMem expert may look at here, and how its tool request becomes a call on the tool plane."""

import json

from baselines.common.tools import Session

TOOLS = (
    "query_metrics",
    "query_logs",
    "search_logs",
    "kubectl_list",
    "kubectl_get",
    "kubectl_describe",
    "query_traces",
    "get_topology",
)
"""The tool-plane tools an OpsMem expert may call."""

MAX_RETRIEVAL_STEPS = 3
"""`agent.llm_args.max_retrieval_steps` of upstream's released configuration."""

OUTPUT_HEAD, OUTPUT_TAIL = 1000, 2000
"""Characters of one tool answer an expert is shown, from its start and from its end."""

CALL_KEYS = ("tool", "tool_name")
NESTED_KEYS = ("arguments", "args", "parameters")
"""Where a model tends to put a tool's arguments when it does not write them beside `\"tool\"`."""

FINAL_STEP_NOTE = "\nYou are at the final retrieval step; conclude if the available information is sufficient."

INSUFFICIENT = (
    "Insufficient information to complete the analysis (max retrieval steps reached or invalid decision/response)."
)
"""Upstream's words for an expert that ran out of steps, reported to the coordinator as its analysis."""

DECISIONS = ("retrieve", "tool_call", "analyze")

LOG_LABELS = ("k8s_namespace_name", "k8s_pod_name", "k8s_container_name", "service_name")
"""The labels a Loki stream carries here."""


def tool_prompt(session: Session, final_step: bool, namespace: str = "") -> str:
    """The \"Tool interface\" of the expert prompt, in upstream's layout over this run's roster."""
    specs = []
    for tool in session.roster():
        if tool["name"] not in TOOLS or tool.get("tier") != "read":
            continue
        schema = tool.get("input_schema") or {}
        required = set(schema.get("required") or [])
        request = {"tool": tool["name"]} | {
            name: _placeholder(field) + ("" if name in required else " (optional)")
            for name, field in (schema.get("properties") or {}).items()
        }
        specs.append(f"- {tool['name']}\n  Request: {json.dumps(request)}\n  {tool.get('description', '')}")
    hint = (
        f"Log streams carry the labels {', '.join(LOG_LABELS)}, and no deployment label. "
        "A name argument is one bare object name: it carries no flag, no label selector and no "
        "namespace, the namespace is fixed for this run, and a workload's name comes from "
        "get_topology or an earlier read, never from a guess."
    )
    if namespace:
        hint += f' The alarms of this incident come from the namespace "{namespace}".'
    prompt = (
        "You can access read-only diagnostic tools over the running system.\n\n"
        'Tool call format: always one JSON object with a "tool" field, and the tool\'s arguments beside it.\n\n'
        "Available tools:\n" + "\n\n".join(specs) + f"\n\n{hint}\n\nOnly JSON format is accepted."
    )
    return prompt + (FINAL_STEP_NOTE if final_step else "")


def _placeholder(field: dict) -> str:
    if field.get("enum"):
        return f"<one of: {', '.join(str(value) for value in field['enum'])}>"
    return f"<{field.get('description') or field.get('type', 'value')}>"


def dispatch(session: Session, content: str | dict) -> str:
    """Run one expert tool request and return what the expert is shown of the answer."""
    request = content
    if isinstance(content, str):
        try:
            request = json.loads(content)
        except json.JSONDecodeError:
            request = None
    if not isinstance(request, dict):
        return f"Missing tool field in request: {content}"
    name = str(request.get("tool") or request.get("tool_name") or "").strip().lower()
    if name not in TOOLS:
        return f"Unsupported tool '{name}' in request: {content}. Supported tools: {', '.join(TOOLS)}"
    arguments = {key: value for key, value in request.items() if key not in (*CALL_KEYS, *NESTED_KEYS)}
    for key in NESTED_KEYS:
        if isinstance(request.get(key), dict):
            arguments |= request[key]
    return shown(json.dumps(session.call(name, arguments), ensure_ascii=False))


def shown(answer: str) -> str:
    """A tool answer cut to its head and its tail, with the cut marked."""
    if len(answer) <= OUTPUT_HEAD + OUTPUT_TAIL:
        return answer
    cut = len(answer) - OUTPUT_HEAD - OUTPUT_TAIL
    return f"{answer[:OUTPUT_HEAD]} ... [{cut} characters cut here] ... {answer[-OUTPUT_TAIL:]}"
