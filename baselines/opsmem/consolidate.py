"""OpsMem's long-term memory consolidation: a finished incident distilled into the library."""

import copy
import logging
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from enum import StrEnum

from baselines.common.tools import Session
from baselines.opsmem import prompts
from baselines.opsmem.diagnose import CaseState, Library, ask_json, normalizer, recall
from baselines.opsmem.errors import InvalidMemory, UnusableAnswer
from baselines.opsmem.ltm import Change, LongTermMemory, content_id, is_uuid

logger = logging.getLogger("marathon.baselines.opsmem.consolidate")

PHASE = "consolidate"
SUBAGENTS = ("PatternAgent", "CaseAgent", "ProcedureAgent")
KNOWLEDGE = {"PatternAgent": "pattern", "CaseAgent": "case", "ProcedureAgent": "procedure"}
_RECORDS = {
    "pattern": ("patterns", "pattern_id"),
    "procedure": ("procedures", "procedure_id"),
    "case": ("cases", "case_id"),
}
_PROPOSAL_NAMESPACE = uuid.UUID("6f1d3c0a-0091-4a0b-9c5e-0b5d5e0a0092")

Gate = Callable[[CaseState], bool]
"""Whether a finished case may be consolidated."""


class Stage(StrEnum):
    GATE = "gate"
    SUMMARIZE = "summarize"
    RESONATE = "resonate"
    REFLECT = "reflect"
    LOCATE = "locate"
    PROPOSE = "propose"
    REVIEW = "review"
    RELATE = "relate"
    RECOVER = "recover"
    COMMIT = "commit"
    DONE = "done"


@dataclass
class Consolidation:
    """What upstream's consolidation pipeline holds between its stages, for one case."""

    stage: Stage = Stage.GATE
    outcome: str = ""
    """Why the consolidation ended: committed, rejected, no-update, nothing-approved, invalid, failed."""
    summary: dict = field(default_factory=dict)
    related: dict = field(default_factory=dict)
    reflection: dict = field(default_factory=dict)
    to_locate: list[str] = field(default_factory=list)
    located: dict[str, dict] = field(default_factory=dict)
    to_propose: list[str] = field(default_factory=list)
    proposals: list[dict] = field(default_factory=list)
    review: dict = field(default_factory=dict)
    approved: list[dict] = field(default_factory=list)
    relations: list[dict] = field(default_factory=list)
    to_recover: list[dict] = field(default_factory=list)
    recovered: bool = False
    retry: bool = False
    asked: bool = False
    """Whether the last `advance` asked the model anything."""

    @classmethod
    def of(cls, case: CaseState) -> "Consolidation":
        raw = case.consolidation
        return cls(**{**raw, "stage": Stage(raw["stage"])}) if raw else cls()


def advance(case: CaseState, session: Session, library: Library, gate: Gate) -> LongTermMemory | None:
    """Run the case's next consolidation stage."""
    state = Consolidation.of(case)
    state.asked = False
    before = copy.deepcopy(state)
    memory = None
    try:
        try:
            memory = _STAGES[state.stage](state, case, session, library, gate)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            # What a model's JSON of the wrong shape raises: `float("high")`, a list as a key.
            raise UnusableAnswer(f"the answer has the wrong shape: {exc!r}") from exc
        state.retry = False
    except UnusableAnswer as exc:
        before.asked = state.asked
        state = before
        if state.retry:
            logger.warning("%s: consolidation abandoned at %s: %s", case.incident_id, state.stage, exc)
            state.stage, state.outcome, state.retry = Stage.DONE, "failed", False
        else:
            logger.info("%s: unusable answer at %s, asking once more: %s", case.incident_id, state.stage, exc)
            state.retry = True
    case.consolidation = asdict(state)
    return memory


def finished(case: CaseState) -> bool:
    return Consolidation.of(case).stage is Stage.DONE


def asked(case: CaseState) -> bool:
    return Consolidation.of(case).asked


def _ask(state: Consolidation, session: Session, prompt: tuple[str, str]) -> dict:
    state.asked = True
    answer = ask_json(session, prompt, PHASE)
    if not isinstance(answer, dict):
        raise UnusableAnswer("the answer must be a JSON object")
    return answer


def _gate(state: Consolidation, case: CaseState, _session: Session, _library: Library, gate: Gate) -> None:
    if case.report is None or not gate(case):
        logger.info("%s: the gate rejected the case, so nothing is consolidated", case.incident_id)
        state.stage, state.outcome = Stage.DONE, "rejected"
    else:
        state.stage = Stage.SUMMARIZE


def _summarize(state: Consolidation, case: CaseState, session: Session, _library: Library, _gate: Gate) -> None:
    answer = _ask(state, session, prompts.consolidation_summary(_memory_package(case)))
    state.summary = {
        "incident_id": case.incident_id,
        "signals": [str(signal) for signal in answer.get("signals") or []],
        "decisive_evidence": answer.get("decisive_evidence") or [],
        "root_cause": answer.get("root_cause", ""),
        "case_summary": answer.get("case_summary", ""),
    }
    state.stage = Stage.RESONATE


def _memory_package(case: CaseState) -> dict:
    """Upstream's diagnosis artifact with its feedback attached."""
    report = case.report or {}
    return {
        "incident_id": case.incident_id,
        "case_symptom": case.alarm,
        "observables": case.stm.graph.observables(),
        "final_belief": case.stm.graph.belief,
        "frontier": case.frontier,
        "graphs": case.stm.snapshots,
        "prediction": report.get("answer", ""),
        "report": report.get("report", ""),
        "memory_context": case.memory_context,
        "expert_traces": [{"expert_name": name, "retrieval_history": held} for name, held in case.histories.items()],
        "feedback": {
            "decision": "accept",
            "comment": "The incident was repaired, and its alerts then stayed quiet for two ticks.",
            "reviewer": "telemetry_gate",
        },
    }


def _resonate(state: Consolidation, _case: CaseState, session: Session, library: Library, _gate: Gate) -> None:
    """The memory the summary resonates with."""
    normalize, asked = normalizer(session, PHASE)
    try:
        resonance = recall(state.summary["signals"], library, normalize)
    finally:
        state.asked = asked()
    state.related = {
        "memory_context": resonance.context,
        "patterns": [{**_entry(hit.pattern), "score": hit.score} for hit in resonance.patterns],
        "procedures": [
            {**_entry(hit.entry), "score": hit.score, "via_pattern_id": hit.via_pattern_id}
            for hit in resonance.procedures
        ],
        "cases": [
            {**_entry(hit.entry), "score": hit.score, "via_pattern_id": hit.via_pattern_id} for hit in resonance.cases
        ],
    }
    state.stage = Stage.REFLECT


def _entry(entry: object) -> dict:
    return {key: list(value) if isinstance(value, tuple) else value for key, value in asdict(entry).items()}


def _reflect(state: Consolidation, case: CaseState, session: Session, _library: Library, _gate: Gate) -> None:
    answer = _ask(state, session, prompts.consolidation_reflection(state.summary, state.related))
    called = [name for name in dict.fromkeys(answer.get("subagent_calls") or []) if name in SUBAGENTS]
    state.reflection = {
        "incident_id": case.incident_id,
        "update_required": bool(answer.get("update_required", False)),
        "reflection": answer.get("reflection", ""),
        "subagent_calls": called,
    }
    if not state.reflection["update_required"]:
        state.stage, state.outcome = Stage.DONE, "no-update"
        return
    # A case or a procedure is linked from a pattern, so the patterns are located whenever either is.
    needs_patterns = "CaseAgent" in called or "ProcedureAgent" in called
    state.to_locate = list(dict.fromkeys((["PatternAgent"] if needs_patterns else []) + called))
    state.to_propose = list(called)
    state.stage = Stage.LOCATE


def _locate(state: Consolidation, case: CaseState, session: Session, _library: Library, _gate: Gate) -> None:
    """One agent's related entries: its resonance candidates, filtered by the model when there are any."""
    if not state.to_locate:
        state.stage = Stage.PROPOSE
        return
    agent = state.to_locate[0]
    kind = KNOWLEDGE[agent]
    id_field = _RECORDS[kind][1]
    candidates = [
        {
            "candidate_id": hit[id_field],
            "candidate_type": kind,
            "score": hit["score"],
            "summary": hit["content"],
            "payload": {key: value for key, value in hit.items() if key != "score"},
        }
        for hit in state.related[_RECORDS[kind][0]]
    ]
    if candidates:
        answer = _ask(state, session, prompts.consolidation_locate_filter(agent, state.summary, candidates))
        kept = [str(item).strip() for item in answer.get("related_candidate_ids") or []]
        candidates = [candidate for candidate in candidates if candidate["candidate_id"] in kept]
    state.located[agent] = {
        "incident_id": case.incident_id,
        "agent_type": agent,
        "query": " | ".join(state.summary["signals"] or [state.summary["root_cause"]]).strip(),
        "candidates": candidates,
        "notes": f"{agent} retained {len(candidates)} related objects after CMR retrieval and LLM filtering.",
    }
    state.to_locate.pop(0)


def _propose(state: Consolidation, case: CaseState, session: Session, _library: Library, _gate: Gate) -> None:
    if not state.to_propose:
        state.stage = Stage.REVIEW
        return
    agent = state.to_propose[0]
    answer = _ask(state, session, prompts.consolidation_proposal(agent, state.summary, state.located[agent]))
    state.proposals += _proposals(answer, case.incident_id, agent, len(state.proposals), "standard")
    state.to_propose.pop(0)


def _proposals(answer: dict, incident_id: str, agent: str, offset: int, source: str) -> list[dict]:
    """The model's node proposals in upstream's normal form, with every new node given its final id."""
    proposals = []
    for index, raw in enumerate(item for item in answer.get("proposals") or [] if isinstance(item, dict)):
        kind, body = str(raw.get("knowledge_type") or ""), raw.get("object")
        if isinstance(body, dict) and kind in _RECORDS and not is_uuid(body.get(_RECORDS[kind][1])):
            bucket, id_field = _RECORDS[kind]
            try:
                stored = getattr(LongTermMemory().apply([Change(kind, "create", object=body)]), bucket)[0]
            except InvalidMemory as exc:
                raise UnusableAnswer(f"a proposed {kind} is not one the store could hold: {exc}") from exc
            body = {**body, id_field: content_id(kind, stored)}
        proposals.append(
            {
                "proposal_id": str(uuid.uuid5(_PROPOSAL_NAMESPACE, f"{incident_id}:{source}:{offset + index}")),
                "incident_id": incident_id,
                "agent_type": agent,
                "knowledge_type": kind,
                "action": str(raw.get("action") or ""),
                "target_id": raw.get("target_id"),
                "object": body,
                "rationale": raw.get("rationale", ""),
                "confidence": float(raw.get("confidence", 0.0)),
                "proposal_source": source,
            }
        )
    return proposals


def _review(state: Consolidation, _case: CaseState, session: Session, _library: Library, _gate: Gate) -> None:
    if not state.proposals:
        state.stage, state.outcome = Stage.DONE, "nothing-approved"
        return
    prompt = prompts.consolidation_review(state.summary, state.reflection, state.proposals, state.related)
    answer = _ask(state, session, prompt)
    verdicts = {item.get("proposal_id"): item for item in answer.get("decisions") or [] if isinstance(item, dict)}
    state.review = {
        "review_notes": answer.get("review_notes", ""),
        "decisions": [
            {
                "proposal_id": proposal["proposal_id"],
                "verdict": verdicts.get(proposal["proposal_id"], {}).get("verdict", "reject"),
                "reason": verdicts.get(proposal["proposal_id"], {}).get("reason", "No reason provided."),
            }
            for proposal in state.proposals
        ],
    }
    passed = {item["proposal_id"] for item in state.review["decisions"] if item["verdict"] == "approve"}
    state.approved = [proposal for proposal in state.proposals if proposal["proposal_id"] in passed]
    state.stage = Stage.RELATE if state.approved else Stage.DONE
    state.outcome = "" if state.approved else "nothing-approved"


def _relate(state: Consolidation, case: CaseState, session: Session, _library: Library, _gate: Gate) -> None:
    """Edges from patterns to the approved nodes."""
    located = state.located.get("PatternAgent") or {
        "incident_id": case.incident_id,
        "agent_type": "PatternAgent",
        "query": "",
        "candidates": [],
        "notes": "PatternAgent locate was not executed.",
    }
    answer = _ask(state, session, prompts.consolidation_relations(state.summary, located, state.approved))
    relations: dict[tuple[str, str, str], dict] = {}
    for index, raw in enumerate(item for item in answer.get("relation_proposals") or [] if isinstance(item, dict)):
        body = dict(raw.get("object") or {})
        ends = (str(body.get("edge_type") or ""), str(body.get("source_id") or ""), str(body.get("target_id") or ""))
        relations.setdefault(
            ends,
            {
                "proposal_id": str(uuid.uuid5(_PROPOSAL_NAMESPACE, f"{case.incident_id}:relation:{index}")),
                "knowledge_type": "relation",
                "action": "create",
                "target_id": None,
                "object": body,
            },
        )
    state.relations = list(relations.values())
    approved = {proposal["proposal_id"]: proposal for proposal in state.approved}
    unlinked = [item for item in answer.get("unlinked_targets") or [] if isinstance(item, dict)]
    state.to_recover = [
        {"proposal": approved[item["proposal_id"]], "comment": str(item.get("recovery_comment") or "").strip()}
        for item in unlinked
        if item.get("proposal_id") in approved and not state.recovered
    ]
    state.stage = Stage.RECOVER if state.to_recover else Stage.COMMIT


def _recover(state: Consolidation, case: CaseState, session: Session, _library: Library, _gate: Gate) -> None:
    """A recovery pattern for one node that links to none."""
    target = state.to_recover[0]
    kinds = {proposal["proposal_id"]: proposal["knowledge_type"] for proposal in state.proposals}
    rejected = [
        {"proposal_id": decision["proposal_id"], "reason": decision["reason"]}
        for decision in state.review["decisions"]
        if decision["verdict"] != "approve" and kinds[decision["proposal_id"]] == "pattern"
    ]
    prompt = prompts.consolidation_pattern_recovery(
        state.summary,
        target["proposal"],
        state.located.get("PatternAgent", {}),
        target["comment"] or "No matching pattern could be synthesized.",
        rejected,
    )
    made = _proposals(
        _ask(state, session, prompt), case.incident_id, "PatternAgent", len(state.approved), "pattern_recovery"
    )
    state.approved += [one for one in made if (one["action"], one["knowledge_type"]) == ("create", "pattern")]
    state.to_recover.pop(0)
    if not state.to_recover:
        state.recovered = True
        state.stage = Stage.RELATE


def _commit(
    state: Consolidation, case: CaseState, _session: Session, library: Library, _gate: Gate
) -> LongTermMemory | None:
    """Apply what the review accepted, through the store's own validation, or apply nothing."""
    changes = [
        Change(item["knowledge_type"], item["action"], item.get("target_id"), item.get("object"))
        for item in {item["proposal_id"]: item for item in state.approved + state.relations}.values()
    ]
    state.stage = Stage.DONE
    if _already_made(library.ltm, changes):
        # The driver writes the memory before the case.
        state.outcome = "committed"
        return None
    try:
        memory = library.ltm.apply(changes)
    except InvalidMemory as exc:
        logger.warning("%s: the approved changes do not make a valid memory: %s", case.incident_id, exc)
        state.outcome = "invalid"
        return None
    state.outcome = "committed"
    logger.info("%s: consolidated %d change(s) into the long-term memory", case.incident_id, len(changes))
    return memory


def _already_made(ltm: LongTermMemory, changes: list[Change]) -> bool:
    """Whether the memory already shows every one of these changes."""
    held = {getattr(entry, id_field) for bucket, id_field in _RECORDS.values() for entry in getattr(ltm, bucket)}
    links = {(link.pattern_id, link.target_id) for link in (*ltm.procedure_links, *ltm.case_links)}
    for change in changes:
        body = change.object or {}
        if change.knowledge_type == "relation":
            made = (str(body.get("source_id")), str(body.get("target_id"))) in links
        elif change.action == "delete":
            made = change.target_id not in held
        else:
            made = body.get(_RECORDS.get(change.knowledge_type, ("", ""))[1]) in held
        if not made:
            return False
    return bool(changes)


_Stage = Callable[[Consolidation, CaseState, Session, Library, Gate], LongTermMemory | None]

_STAGES: dict[Stage, _Stage] = {
    Stage.GATE: _gate,
    Stage.SUMMARIZE: _summarize,
    Stage.RESONATE: _resonate,
    Stage.REFLECT: _reflect,
    Stage.LOCATE: _locate,
    Stage.PROPOSE: _propose,
    Stage.REVIEW: _review,
    Stage.RELATE: _relate,
    Stage.RECOVER: _recover,
    Stage.COMMIT: _commit,
}
