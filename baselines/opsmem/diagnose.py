"""One OpsMem diagnosis as a resumable cursor: at most one model call per `advance`."""

import copy
import hashlib
import json
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from enum import StrEnum

from baselines import lifecycle
from baselines.common import contract
from baselines.common.tools import Session
from baselines.opsmem import claims, cmr, experts, prompts
from baselines.opsmem.errors import EmbedderFailed, ModelUnreachable, UnusableAnswer
from baselines.opsmem.ltm import LongTermMemory
from baselines.opsmem.stm import REPORT, ShortTermMemory

logger = logging.getLogger("marathon.baselines.opsmem.diagnose")

MAX_ROUNDS = 3
"""`agent.llm_args.session_max_steps` of upstream's configuration, and the paper's three rounds."""

MAX_EXPERTS = 3
"""How many of the planned expert calls a round runs."""

MAX_STALLS = 3
"""How many ticks a case may end on an answer that was unusable twice before it is abandoned."""

PHASE = "diagnose"

NAMESPACE_LABELS = ("k8s_namespace_name", "namespace")
"""Where an alert names its namespace: the application rules group by the first, the kube-state rules carry the second."""


class Cursor(StrEnum):
    """The next model call of a case."""

    INGEST_NODES = "ingest-nodes"
    INGEST_HYPOTHESES = "ingest-hypotheses"
    BELIEF = "belief"
    PLAN = "plan"
    EXPERT_DECIDE = "expert-decide"
    EXPERT_CONTENT = "expert-content"
    UPDATE = "update"
    DECIDE = "decide"
    DONE = "done"
    FAILED = "failed"


class Outcome(StrEnum):
    PROGRESS = "progress"
    """The case moved, or is owed its one retry."""
    STALLED = "stalled"
    """The answer was unusable twice."""
    UNREACHABLE = "unreachable"
    """The model did not answer at all."""


@dataclass(frozen=True)
class Library:
    """The long-term memory a tick diagnoses against, and the embedder that matches into it."""

    ltm: LongTermMemory
    embed: cmr.Embed
    digest: str
    """`ltm.digest()`, computed once, because every resonance is keyed on it."""


@dataclass
class CaseState:
    """Everything upstream's loop keeps in local variables, for one incident."""

    incident_id: str
    alarm: str
    workload: str | None = None
    """The workload the incident's alerts name, if any: the last resort of a claim's artifact."""
    namespace: str = ""
    """The namespace those alerts name, which the expert's tool text passes on."""
    cursor: Cursor = Cursor.INGEST_NODES
    stm: ShortTermMemory = field(default_factory=ShortTermMemory)
    evidence_ids: list[str] = field(default_factory=list)
    round: int = 0
    frontier: dict = field(default_factory=dict)
    """The round's frontier."""
    plan: list[dict] = field(default_factory=list)
    plan_index: int = 0
    retrieve_step: int = 0
    decision: dict | None = None
    histories: dict[str, list[list[str]]] = field(default_factory=dict)
    """Each expert's tool requests and answers."""
    analyses: list[dict] = field(default_factory=list)
    memory_key: str = ""
    memory_context: str = ""
    retry: bool = False
    stalls: int = 0
    report: dict | None = None
    """The final report-or-refine answer, which consolidation is handed."""
    pending_claim: dict | None = None
    """A claim the driver has not yet published, as `claims.encode` writes it."""
    repaired: bool = False
    """Whether the shell was ever seen to have repaired this incident."""
    consolidation: dict | None = None

    @property
    def in_flight(self) -> bool:
        return self.cursor not in (Cursor.INGEST_NODES, Cursor.DONE, Cursor.FAILED)

    @property
    def next_step_calls_a_tool(self) -> bool:
        """Whether the next `advance` makes a tool call after its model call, which the turn must also have room for."""
        return self.cursor is Cursor.EXPERT_CONTENT and (self.decision or {}).get("decision") != "analyze"

    def to_dict(self) -> dict:
        return {**asdict(self), "stm": self.stm.to_dict()}

    @classmethod
    def from_dict(cls, raw: dict) -> "CaseState":
        return cls(**{**raw, "cursor": Cursor(raw["cursor"]), "stm": ShortTermMemory.from_dict(raw["stm"])})


def open_case(incident_id: str, alerts: list[dict]) -> CaseState:
    """A new case over the alerts an incident holds now."""
    labels = [alert.get("labels") or {} for alert in alerts]
    return CaseState(
        incident_id=incident_id,
        alarm=describe_alarms(alerts),
        workload=next((name for name in map(contract.workload_of, labels) if name), None),
        namespace=next((str(one[key]) for one in labels for key in NAMESPACE_LABELS if one.get(key)), ""),
    )


def describe_alarms(alerts: list[dict]) -> str:
    """One incident's alerts as the alarm text OpsMem ingests, in the layout of upstream's `_build_alarm_description`: rule, severity, the instance it names, and when it first fired."""
    lines = []
    for index, alert in enumerate(alerts, start=1):
        labels = alert.get("labels") or {}
        detail = ", ".join(f"{key}={value}" for key, value in sorted(labels.items()) if key != "alertname")
        lines.append(
            f"[Alert#{index}] {alert.get('rule_id') or 'unknown'} level {labels.get('severity', 'P?')} "
            f"on instance {contract.workload_of(labels) or 'unknown'} "
            f"started at t+{float(alert.get('fired_at_s') or 0.0):.0f}s: {detail}"
        )
    return (
        "Incoming infrastructure alarms:\n"
        + "\n".join(lines)
        + "\nTelemetry (metrics/logs/traces/cluster state) is available for expert agents to investigate."
    )


def advance(case: CaseState, session: Session, library: Library) -> Outcome:
    """Make the case's next model call and apply its answer."""
    try:
        if case.cursor not in _BEFORE_MEMORY and _resonate(case, session, library):
            return Outcome.PROGRESS
        _STEPS[case.cursor](case, session)
    except ModelUnreachable as exc:
        logger.warning("%s: the model did not answer at %s: %s", case.incident_id, case.cursor, exc)
        return Outcome.UNREACHABLE
    except UnusableAnswer as exc:
        return _unusable(case, exc)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        # A step reads a model's JSON, and these are what JSON of the wrong shape raises: a list where a name was asked for, a word where a number was.
        return _unusable(case, UnusableAnswer(f"the answer has the wrong shape: {exc!r}"))
    case.retry = False
    return Outcome.PROGRESS


def _unusable(case: CaseState, exc: UnusableAnswer) -> Outcome:
    if not case.retry:
        logger.info("%s: unusable answer at %s, asking once more: %s", case.incident_id, case.cursor, exc)
        case.retry = True
        return Outcome.PROGRESS
    case.retry = False
    if case.cursor in (Cursor.EXPERT_DECIDE, Cursor.EXPERT_CONTENT):
        # Upstream's own rule for an expert it cannot parse: the retrieval step is spent.
        _spend_retrieval_step(case)
        return Outcome.PROGRESS
    case.stalls += 1
    logger.warning("%s: unusable answer twice at %s (stall %d): %s", case.incident_id, case.cursor, case.stalls, exc)
    if case.stalls >= MAX_STALLS:
        case.cursor = Cursor.FAILED
    return Outcome.STALLED


def ask_json(session: Session, prompt: tuple[str, str], phase: str = PHASE) -> object:
    """One model call whose answer must be JSON."""
    system, user = prompt
    answer = session.ask([{"role": "system", "content": system}, {"role": "user", "content": user}], phase=phase)
    if answer.error:
        raise ModelUnreachable(answer.error)
    return parse_json(answer.text)


def parse_json(text: str) -> object:
    """Upstream's `parse_json_response`: a fenced block, a `json` prefix, or the first object in prose."""
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)\s*```", text, flags=re.S | re.I)
    if fenced:
        text = fenced.group(1).strip()
    elif text.lower().startswith("json"):
        text = text[4:].strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        decoder = json.JSONDecoder()
        for index, character in enumerate(text):
            if character in "{[":
                try:
                    return decoder.raw_decode(text, index)[0]
                except json.JSONDecodeError:
                    continue
    raise UnusableAnswer(f"no JSON in the answer: {text[:80]!r}")


def resonance_key(observables: list[str], library: Library) -> str:
    return hashlib.sha256(json.dumps([library.digest, observables]).encode()).hexdigest()


def normalizer(session: Session, phase: str = PHASE) -> tuple[cmr.Normalize, Callable[[], bool]]:
    """CMR's one model call, and a way to learn afterwards whether it was made."""
    made: list[bool] = []

    def normalize(observables: list[str]) -> list[str]:
        made.append(True)
        answer = ask_json(session, prompts.normalize_signals(observables), phase)
        signals = answer.get("signals") if isinstance(answer, dict) else None
        if not isinstance(signals, list):
            raise UnusableAnswer("the normalization answer has no list of signals")
        return [str(signal) for signal in signals]

    return normalize, lambda: bool(made)


def recall(observables: list[str], library: Library, normalize: cmr.Normalize) -> cmr.Resonance:
    """Cross-memory resonance, or nothing when the embedder fails."""

    def embed(texts: Sequence[str]) -> list[list[float]]:
        try:
            return library.embed(texts)
        except Exception as exc:
            raise EmbedderFailed(repr(exc)) from exc

    try:
        return cmr.resonate(observables, library.ltm, embed, normalize)
    except EmbedderFailed:
        logger.exception("the embedder failed, so this step has no memory context")
        return cmr.Resonance()


def _stale(case: CaseState, library: Library) -> str | None:
    """The key the case's memory context should carry, if it does not carry it yet."""
    key = resonance_key(case.stm.graph.observables(), library)
    return None if key == case.memory_key else key


def resonance_due(case: CaseState, library: Library) -> bool:
    """Whether the case's next `advance` will embed: its graph or the memory changed, and the memory holds something to match against."""
    return case.cursor not in _BEFORE_MEMORY and bool(library.ltm.patterns) and _stale(case, library) is not None


def _resonate(case: CaseState, session: Session, library: Library) -> bool:
    """Bring the memory context up to date with the graph."""
    key = _stale(case, library)
    if key is None:
        return False
    normalize, asked = normalizer(session)
    case.memory_context = recall(case.stm.graph.observables(), library, normalize).context
    case.memory_key = key
    return asked()


def _ingest_nodes(case: CaseState, session: Session) -> None:
    answer = _mapping(ask_json(session, prompts.ingest_nodes(case.alarm)))
    symptom, evidence = answer.get("symptom_node"), answer.get("isolated_evidence")
    if not isinstance(symptom, str) or not symptom.strip() or not isinstance(evidence, list):
        raise UnusableAnswer("the ingest answer needs a symptom_node and a list of isolated_evidence")
    case.evidence_ids = case.stm.ingest_nodes(symptom, [str(item) for item in evidence])
    case.cursor = Cursor.INGEST_HYPOTHESES


def _ingest_hypotheses(case: CaseState, session: Session) -> None:
    nodes = case.stm.graph.nodes
    symptom = {"id": case.stm.symptom_id, "label": nodes[case.stm.symptom_id].label}
    evidence = [{"id": node_id, "label": nodes[node_id].label} for node_id in case.evidence_ids]
    answer = _mapping(ask_json(session, prompts.ingest_hypotheses(symptom, evidence)))
    if not answer.get("candidates"):
        raise UnusableAnswer("the ingest answer proposes no hypothesis")
    _apply(case, lambda stm: stm.ingest_hypotheses(case.evidence_ids, answer["candidates"], answer["edges"]))
    case.cursor = Cursor.BELIEF


def _belief(case: CaseState, session: Session) -> None:
    """The belief text, which opens the case and closes every round."""
    answer = _mapping(ask_json(session, prompts.belief_text(case.stm.graph.description())))
    if not isinstance(answer.get("belief"), str):
        raise UnusableAnswer("the belief answer has no belief text")
    case.stm.graph.belief = answer["belief"]
    if case.round == 0:
        _start_round(case)
        return
    case.frontier = case.stm.frontier()
    if case.stm.fsm.maybe_transit(case.stm.graph) or case.round >= MAX_ROUNDS:
        case.cursor = Cursor.DECIDE
    else:
        _start_round(case)


def _start_round(case: CaseState) -> None:
    case.round += 1
    case.stm.fsm.tick_step()
    case.frontier = case.stm.frontier()
    case.plan, case.plan_index, case.analyses = [], 0, []
    case.cursor = Cursor.PLAN


def _plan(case: CaseState, session: Session) -> None:
    answer = ask_json(session, prompts.plan_expert_calls(case.frontier, case.memory_context))
    if not isinstance(answer, list):
        raise UnusableAnswer("the plan must be a list of expert calls")
    plan = []
    for item in answer[:MAX_EXPERTS]:
        name = item.get("expert_name") if isinstance(item, dict) else None
        if not isinstance(name, str) or name not in prompts.EXPERT_DESCRIPTIONS:
            raise UnusableAnswer(f"the plan names no known expert: {item}")
        plan.append({"expert_name": name, "task": str(item.get("task") or "").strip()})
    case.plan = plan
    _next_expert(case)


def _next_expert(case: CaseState) -> None:
    case.retrieve_step, case.decision = 0, None
    case.cursor = Cursor.EXPERT_DECIDE if case.plan_index < len(case.plan) else Cursor.UPDATE


def _expert_prompt(case: CaseState, session: Session) -> tuple[str, str]:
    expert = case.plan[case.plan_index]["expert_name"]
    final_step = case.retrieve_step >= experts.MAX_RETRIEVAL_STEPS - 1
    return prompts.expert_step(
        expert,
        experts.tool_prompt(session, final_step, case.namespace),
        case.stm.graph.belief,
        case.histories.get(expert, []),
        case.frontier,
        case.memory_context,
        case.decision,
    )


def _expert_decide(case: CaseState, session: Session) -> None:
    answer = _mapping(ask_json(session, _expert_prompt(case, session)))
    if "type" not in answer or answer.get("decision") not in experts.DECISIONS:
        raise UnusableAnswer(f"the expert decision must be one of {experts.DECISIONS}")
    case.decision = answer
    case.cursor = Cursor.EXPERT_CONTENT


def _expert_content(case: CaseState, session: Session) -> None:
    answer = _mapping(ask_json(session, _expert_prompt(case, session)))
    decision = case.decision or {}
    if (answer.get("type"), answer.get("decision")) != (decision.get("type"), decision.get("decision")):
        raise UnusableAnswer("the expert content does not repeat the decision it follows")
    content = answer.get("content")
    if not isinstance(content, str | dict):
        raise UnusableAnswer("the expert content must be a string, or a tool request as an object")
    if decision["decision"] == "analyze":
        _finish_expert(case, content if isinstance(content, str) else json.dumps(content))
        return
    if not content:
        _finish_expert(case, experts.INSUFFICIENT)
        return
    request = content.strip() if isinstance(content, str) else json.dumps(content)
    expert = case.plan[case.plan_index]["expert_name"]
    case.histories.setdefault(expert, []).append([request, experts.dispatch(session, content)])
    _spend_retrieval_step(case)


def _spend_retrieval_step(case: CaseState) -> None:
    case.retrieve_step += 1
    case.decision = None
    if case.retrieve_step >= experts.MAX_RETRIEVAL_STEPS:
        _finish_expert(case, experts.INSUFFICIENT)
    else:
        case.cursor = Cursor.EXPERT_DECIDE


def _finish_expert(case: CaseState, analysis: str) -> None:
    case.analyses.append({**case.plan[case.plan_index], "analysis": analysis})
    case.plan_index += 1
    _next_expert(case)


def _update(case: CaseState, session: Session) -> None:
    prompt = prompts.stm_update(case.stm.graph.belief, case.stm.graph.description(), case.analyses, case.memory_context)
    answer = _mapping(ask_json(session, prompt))

    def apply(stm: ShortTermMemory) -> None:
        stm.apply_update(case.frontier, answer.get("edit", []), answer["nodes"], answer["edges"])
        stm.backtrack(case.frontier)

    _apply(case, apply)
    case.cursor = Cursor.BELIEF


def _decide(case: CaseState, session: Session) -> None:
    """Report or refine."""
    forced = case.round >= MAX_ROUNDS or case.stm.fsm.state == REPORT
    categories, _artifact = lifecycle.rca_vocabulary(session)
    prompt = prompts.report_or_refine(
        case.stm.graph.belief,
        case.stm.graph.description(),
        forced,
        case.frontier,
        case.memory_context,
        claims.claim_rules(session),
        case.stm.runners_up(case.frontier, claims.MAX_ALTERNATES),
    )
    answer = _mapping(ask_json(session, prompt))
    if answer.get("type") == 1:
        # A report asked for twice is not asked for a third time.
        report = claims.diagnosis_from(answer, categories, True, case.workload if case.retry else None)
        if report is None:
            raise UnusableAnswer("the final report carries no claim worth publishing")
        case.report = answer
        case.pending_claim = claims.encode(report)
        case.cursor = Cursor.DONE
        return
    if answer.get("type") != 2 or forced or not answer.get("candidates"):
        raise UnusableAnswer("the answer must be a type 1 report, or a type 2 refinement before the round limit")
    _apply(case, lambda stm: stm.refine(case.frontier, answer["candidates"]))
    hypothesis = claims.diagnosis_from(answer, categories, committed=False)
    if hypothesis is not None:
        case.pending_claim = claims.encode(hypothesis)
    _start_round(case)


def _mapping(answer: object) -> dict:
    if not isinstance(answer, dict):
        raise UnusableAnswer("the answer must be a JSON object")
    return answer


def _apply(case: CaseState, change: Callable[[ShortTermMemory], None]) -> None:
    """Apply a model's answer to the graph, or to nothing: a malformed answer leaves no half-edit."""
    trial = copy.deepcopy(case.stm)
    try:
        change(trial)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise UnusableAnswer(f"the answer does not fit the graph: {exc!r}") from exc
    case.stm = trial


_STEPS: dict[Cursor, Callable[[CaseState, Session], None]] = {
    Cursor.INGEST_NODES: _ingest_nodes,
    Cursor.INGEST_HYPOTHESES: _ingest_hypotheses,
    Cursor.BELIEF: _belief,
    Cursor.PLAN: _plan,
    Cursor.EXPERT_DECIDE: _expert_decide,
    Cursor.EXPERT_CONTENT: _expert_content,
    Cursor.UPDATE: _update,
    Cursor.DECIDE: _decide,
}

_BEFORE_MEMORY = (Cursor.INGEST_NODES, Cursor.INGEST_HYPOTHESES, Cursor.BELIEF)
"""The calls that are not shown the long-term memory context, so they do not wait on a resonance."""
