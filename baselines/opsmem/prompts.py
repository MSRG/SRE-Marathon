"""OpsMem's prompts, copied verbatim from the published code."""

import json

UPSTREAM_COMMIT = "a22580297251ff7b5a24ce1fdab649b7df189e22"

COORDINATOR = "SRE_Commander"

SYSTEM_PROMPTS: dict[str, str] = {
    "SRE_Commander": """
- Role: SRE Commander
- Role description: Coordinate the incident investigation, maintain the current frontier hypothesis, dispatch specialist agents when telemetry inspection is needed, and decide whether the evidence is sufficient for a final report.
- Constraints:
  1) Use only the provided incident description, STM graph, LTM context, and telemetry snapshots.
  2) Do not include private operational knowledge, hidden assumptions, or unsupported root-cause knowledge.
  3) Keep decisions concise, evidence-grounded, and aligned with the requested JSON schema.
""".strip(),
    "Linux_Agent": """
- Role: Linux Agent
- Role description: Inspect host, process, filesystem, shell, log, and resource-state evidence when requested by the SRE Commander.
- Constraints:
  1) Use only the provided telemetry snapshots and tool outputs.
  2) Do not fabricate commands, observations, or conclusions.
  3) Keep the analysis concise and explicitly tied to retrieved evidence.
""".strip(),
    "DBA_Agent": """
- Role: DBA Agent
- Role description: Inspect database availability, connection, query, timeout, and database-metric evidence when requested by the SRE Commander.
- Constraints:
  1) Use only the provided telemetry snapshots and tool outputs.
  2) Do not infer database behavior without evidence in the current case.
  3) Keep the analysis concise and explicitly tied to retrieved evidence.
""".strip(),
    "Kubernetes_Agent": """
- Role: Kubernetes Agent
- Role description: Inspect pod, container, deployment, scheduling, readiness, restart, and node-state evidence when requested by the SRE Commander.
- Constraints:
  1) Use only the provided telemetry snapshots and tool outputs.
  2) Do not infer cluster behavior without evidence in the current case.
  3) Keep the analysis concise and explicitly tied to retrieved evidence.
""".strip(),
    "Network_Agent": """
- Role: Network Agent
- Role description: Inspect connectivity, timeout, DNS, dependency, and cross-service communication evidence when requested by the SRE Commander.
- Constraints:
  1) Use only the provided telemetry snapshots and tool outputs.
  2) Do not infer packet loss, DNS failure, or dependency failure without evidence in the current case.
  3) Keep the analysis concise and explicitly tied to retrieved evidence.
""".strip(),
}

EXPERT_DESCRIPTIONS: dict[str, str] = {
    "Linux_Agent": "Investigates host, process, resource, shell, log, and metric evidence.",
    "DBA_Agent": "Investigates database availability, connection pools, slow queries, and DB-related symptoms.",
    "Kubernetes_Agent": "Investigates pod/container restarts, readiness, scheduling, and resource pressure.",
    "Network_Agent": "Investigates timeout, packet loss, DNS, connectivity, and dependency symptoms.",
}

NO_MEMORY = "No long-term memory context is available for this step."
NO_HISTORY = "No telemetry has been queried yet."


def _json_block(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


def _memory_block(memory_context: str) -> str:
    return memory_context or NO_MEMORY


def ingest_nodes(symptom: str) -> tuple[str, str]:
    system_prompt = f"""
{SYSTEM_PROMPTS[COORDINATOR]}

Task: extract the initial OpsMem graph nodes from one operational incident description.

Return only valid JSON with this exact schema:
{{
  "symptom_node": "one concise user-visible or externally observable failure signal",
  "isolated_evidence": ["objective evidence item 1", "objective evidence item 2"]
}}

Rules:
- Create exactly one symptom_node.
- Extract only facts stated in the input; do not infer a root cause here.
- Keep isolated_evidence objective and compact. Merge closely related facts to avoid over-fragmentation.
- Prefer 1-5 evidence items. Use an empty list only when the input contains no objective evidence.
- Output JSON only, with no markdown or explanation.
""".strip()

    user_prompt = f"""
Incident description:
{symptom}
""".strip()
    return system_prompt, user_prompt


def ingest_hypotheses(symptom: dict[str, str], evidence: list[dict[str, str]]) -> tuple[str, str]:
    """`symptom` and each of `evidence` are `{\"id\": node id, \"label\": node label}`."""
    system_prompt = f"""
{SYSTEM_PROMPTS[COORDINATOR]}

Task: generate level-1 root-cause hypotheses from the Symptom and Evidence nodes.

Return only valid JSON with this exact schema:
{{
  "candidates": [
    {{"id": "h001", "label": "short hypothesis", "confidence": 0.0, "why": "brief evidence-grounded rationale"}}
  ],
  "edges": [
    {{"src": "evidence node id", "dst": "candidate id", "relation": "support"}}
  ]
}}

Rules:
- Generate 2-4 coarse level-1 hypotheses.
- confidence must be a float from 0.0 to 1.0.
- relation must be either "support" or "refute".
- Every edge src must be one of the provided evidence IDs, and every dst must be one of your candidate IDs.
- Use only operational evidence provided in the input. Do not invent telemetry.
- Output JSON only, with no markdown or explanation.
""".strip()

    user_prompt = f"""
Symptom node:
{_json_block(symptom)}

Evidence nodes:
{_json_block(evidence)}
""".strip()
    return system_prompt, user_prompt


def plan_expert_calls(frontier: dict, memory_context: str) -> tuple[str, str]:
    system_prompt = f"""
{SYSTEM_PROMPTS[COORDINATOR]}

Task: decide which expert agents should inspect telemetry for the current frontier hypothesis.

Return only valid JSON as a list with this exact item schema:
[
  {{"expert_name": "Agent_Name", "task": "specific telemetry question for that agent"}}
]

Rules:
- Return [] if no expert call is needed.
- Select only agents listed in expert_descriptions.
- Prefer 1-3 calls that directly test, support, or refute the frontier.
- The task must be concrete and telemetry-oriented, not a generic request.
- Use memory context as supporting context only; the current frontier remains primary.
- Output JSON only, with no markdown or explanation.
""".strip()

    user_prompt = f"""
Current frontier hypothesis:
{_json_block(frontier)}

Available expert agents:
{_json_block(EXPERT_DESCRIPTIONS)}

Long-term memory context:
{_memory_block(memory_context)}
""".strip()
    return system_prompt, user_prompt


EXPERT_DECISION_TASK = """
Task: decide whether more telemetry is required before producing your expert analysis.

Return only valid JSON with this exact schema:
{"type": 2, "decision": "tool_call"}

Rules:
- type is 2 because this open-source example exposes telemetry through the provided tool interface.
- decision must be one of: "tool_call", "retrieve", "analyze".
- Use "tool_call" when a listed telemetry query can test the assigned task/current frontier and has not already been used.
- Use "retrieve" only if the tool interface explicitly provides a retrieval-style command.
- Use "analyze" when existing belief, memory context, frontier, task, and history are sufficient for a concise expert conclusion.
- Do not repeat equivalent historical tool calls.
- Output JSON only, with no markdown or explanation.
""".strip()


def _expert_content_task(decision: dict) -> str:
    return f"""
Task: generate content consistent with the previous decision.

Previous decision:
{_json_block(decision)}

Return only valid JSON with this exact schema:
{{"type": {decision["type"]}, "decision": "{decision["decision"]}", "content": "..."}}

Rules:
- Keep type and decision exactly the same as the previous decision.
- If decision is "tool_call" or "retrieve", content must be one executable/request string accepted by the provided tool interface.
- If decision is "analyze", content must be a concise expert analysis grounded in the assigned task, belief, memory context, frontier, and telemetry history.
- Do not fabricate telemetry or claim checks that are not present in history.
- Output JSON only, with no markdown or explanation.
""".strip()


def expert_step(
    expert_name: str,
    tool_prompt: str,
    belief: str,
    history: list,
    frontier: dict,
    memory_context: str,
    decision: dict | None = None,
) -> tuple[str, str]:
    """The expert's decision prompt, or its content prompt once `decision` is what it decided."""
    task_prompt = EXPERT_DECISION_TASK if decision is None else _expert_content_task(decision)
    system_prompt = f"""
{SYSTEM_PROMPTS[expert_name]}

{task_prompt}
""".strip()

    user_prompt = f"""
Tool interface:
{tool_prompt}

Current belief:
{belief}

Current frontier hypothesis:
{_json_block(frontier)}

Telemetry history:
{_json_block(history) if history else NO_HISTORY}

Long-term memory context:
{_memory_block(memory_context)}
""".strip()
    return system_prompt, user_prompt


def stm_update(belief: str, graph: dict, analyses: list[dict], memory_context: str) -> tuple[str, str]:
    system_prompt = f"""
{SYSTEM_PROMPTS[COORDINATOR]}

Task: update the short-term memory graph after expert analysis.

Return only valid JSON with this exact schema:
{{
  "edit": [
    {{"node_id": "existing hypothesis node id", "confidence": 0.0, "why": "updated rationale"}}
  ],
  "nodes": [
    {{"id": "n001", "node_type": "Evidence", "label": "new evidence"}},
    {{"id": "h101", "node_type": "Hypothesis", "label": "new hypothesis", "confidence": 0.0, "why": "brief rationale"}}
  ],
  "edges": [
    {{"src": "source id", "dst": "target id", "relation": "support"}}
  ]
}}

Rules:
- edit may update confidence/why for existing hypothesis nodes only.
- nodes may contain only Evidence or Hypothesis.
- relation must be one of: "support", "refute", "refines".
- Use temporary ids for new nodes, and use existing ids from graph_description for existing nodes.
- Add new Evidence only when it comes from expert analysis or telemetry history.
- Add new Hypothesis only when it is a meaningful refinement or alternative supported by the evidence.
- Output empty lists when no graph update is justified.
- Output JSON only, with no markdown or explanation.
""".strip()

    user_prompt = f"""
Current belief:
{belief}

Current STM graph:
{_json_block(graph)}

Expert analyses:
{_json_block(analyses)}

Long-term memory context:
{_memory_block(memory_context)}
""".strip()
    return system_prompt, user_prompt


CLAIM_RULES = """
Additional output required by the system this diagnosis is reported to. OpsMem's own fields above are unchanged.
- Add a "claim" object to a type 1 answer: {{"services": ["..."], "category": "...", "artifact": "..."}}. Add it to a type 2 answer too when the frontier already names a component.
- services lists the names of the services at fault, as they appear in the alarms and the telemetry.
- category must be one of: {categories}.
- artifact is {artifact}
- Add "alternates": one object with the same three fields for each hypothesis under "Runner-up hypotheses", in that order. Use [] when none is listed.
""".strip()
"""Ours, not OpsMem's."""


def report_or_refine(
    belief: str,
    graph: dict,
    force_report: bool,
    frontier: dict,
    memory_context: str,
    claim_rules: str = "",
    runners_up: list[dict] | None = None,
) -> tuple[str, str]:
    """Upstream's prompt when `claim_rules` is empty, and upstream's prompt plus our block otherwise."""
    system_prompt = f"""
{SYSTEM_PROMPTS[COORDINATOR]}

Task: decide whether OpsMem should produce the final report or refine the frontier into deeper hypotheses.

If reporting, return only valid JSON with this exact schema:
{{
  "type": 1,
  "answer": "short root-cause answer",
  "report": "concise evidence-grounded incident report"
}}

If refining, return only valid JSON with this exact schema:
{{
  "type": 2,
  "candidates": [
    {{"label": "deeper hypothesis", "confidence": 0.0, "why": "brief rationale"}}
  ]
}}

Rules:
- type 1 means final report; type 2 means refine.
- If force_report is true, return type 1.
- Return type 1 when the current frontier is sufficiently supported and no important competing explanation remains.
- Return type 2 when the frontier is still broad and should be split into 2-4 more specific hypotheses.
- confidence must be a float from 0.0 to 1.0.
- Do not fabricate evidence. Reports must cite only provided graph/belief/memory context.
- Output JSON only, with no markdown or explanation.
""".strip()

    user_prompt = f"""
Force final report:
{force_report}

Current belief:
{belief}

Current frontier hypothesis:
{_json_block(frontier)}

Current STM graph:
{_json_block(graph)}

Long-term memory context:
{_memory_block(memory_context)}
""".strip()
    if claim_rules:
        system_prompt = f"{system_prompt}\n\n{claim_rules}"
        user_prompt = f"{user_prompt}\n\nRunner-up hypotheses:\n{_json_block(runners_up or [])}"
    return system_prompt, user_prompt


def belief_text(graph: dict) -> tuple[str, str]:
    system_prompt = """Generate a concise reasoning consensus from the current OpsMem inference graph.
Return JSON only with this exact schema: {"belief": "..."}.
Base the belief only on the provided Symptom, Evidence, and Hypothesis nodes and their edges."""
    user_prompt = f"""Current inference graph:
{json.dumps(graph, ensure_ascii=False, indent=2)}"""
    return system_prompt, user_prompt


def normalize_signals(observables: list[str]) -> tuple[str, str]:
    system_prompt = """
You normalize short-term diagnostic memory into reusable operational query signals.
Given symptom/evidence texts from the current incident, output concise normalized signals for long-term memory matching.
Rules:
- Preserve concrete components, metrics, log symptoms, and failure surfaces.
- Remove duplicate wording and incidental prose.
- Do not infer a root cause unless it is explicitly stated by the evidence.
- Return JSON only: {"signals": ["..."]}.
""".strip()
    user_prompt = "Short-term memory observables:\n" + "\n".join(f"- {item}" for item in observables)
    return system_prompt, user_prompt


def _dump(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def consolidation_summary(package: dict) -> tuple[str, str]:
    system_prompt = (
        "You are MetaAgent. Summarize a resolved incident into compact memory-consolidation-ready JSON. "
        "Output JSON only with keys: incident_id, signals, decisive_evidence, root_cause, case_summary."
    )
    user_prompt = f"Resolved memory package:\n{_dump(package)}"
    return system_prompt, user_prompt


def consolidation_reflection(summary: dict, related_memory: dict) -> tuple[str, str]:
    system_prompt = (
        "You are MetaAgent. Decide whether the resolved incident should be consolidated into long-term memory. "
        "Output JSON only with keys: incident_id, update_required, reflection, subagent_calls. "
        "Allowed subagent_calls: PatternAgent, CaseAgent, ProcedureAgent."
    )
    user_prompt = f"Incident summary:\n{_dump(summary)}\n\nRelated long-term memory context:\n{_dump(related_memory)}"
    return system_prompt, user_prompt


def consolidation_locate_filter(agent_type: str, summary: dict, candidates: list[dict]) -> tuple[str, str]:
    system_prompt = (
        f"You are {agent_type}. Filter retrieved memory objects and keep only the related ones. "
        "Output JSON only with key 'related_candidate_ids', which must be a list of candidate_id strings. "
        "Do not create new objects. Do not explain unselected candidates."
    )
    user_prompt = f"Incident summary:\n{_dump(summary)}\n\nRetrieved candidates:\n{_dump(candidates)}"
    return system_prompt, user_prompt


def consolidation_proposal(agent_type: str, summary: dict, locate_result: dict) -> tuple[str, str]:
    system_prompt = (
        f"You are {agent_type}. Based on the incident summary and located memory objects, propose long-term memory changes. "
        "Output JSON only with key 'proposals'. Each proposal must contain: proposal_id, knowledge_type, "
        "action(create/delete), target_id, object, rationale, confidence. "
        "Do not output edges. Proposals in this step are node proposals only."
    )
    user_prompt = f"Incident summary:\n{_dump(summary)}\n\nLocate result:\n{_dump(locate_result)}"
    return system_prompt, user_prompt


def consolidation_review(
    summary: dict, reflection: dict, proposals: list[dict], related_memory: dict
) -> tuple[str, str]:
    system_prompt = (
        "You are MetaAgent. Review long-term memory consolidation proposals. Output JSON only with keys: decisions and review_notes. "
        "Each item in decisions must contain: proposal_id, verdict(approve/reject), reason."
    )
    user_prompt = (
        f"Incident summary:\n{_dump(summary)}\n\n"
        f"Reflection decision:\n{_dump(reflection)}\n\n"
        f"Proposals:\n{_dump(proposals)}\n\n"
        f"Related long-term memory:\n{_dump(related_memory)}"
    )
    return system_prompt, user_prompt


def consolidation_relations(
    summary: dict, pattern_locate_result: dict, approved_node_proposals: list[dict]
) -> tuple[str, str]:
    system_prompt = (
        "You are MetaAgent. Synthesize pattern relations for approved case and procedure proposals. "
        "Output JSON only with keys: relation_proposals, unlinked_targets, notes. "
        "Each relation_proposal must contain: proposal_id, knowledge_type=relation, action=create, object, rationale, confidence. "
        "Each relation object must contain: edge_type(pattern_case or pattern_procedure), source_id, target_id, weight. "
        "Each unlinked_targets item must contain: proposal_id, knowledge_type, recovery_comment."
    )
    user_prompt = (
        f"Incident summary:\n{_dump(summary)}\n\n"
        f"Filtered pattern locate result:\n{_dump(pattern_locate_result)}\n\n"
        f"Approved node proposals:\n{_dump(approved_node_proposals)}"
    )
    return system_prompt, user_prompt


def consolidation_pattern_recovery(
    summary: dict,
    target_proposal: dict,
    pattern_locate_result: dict,
    recovery_comment: str,
    rejected_pattern_reviews: list[dict],
) -> tuple[str, str]:
    system_prompt = (
        "You are PatternAgent. A case or procedure proposal cannot be linked to any existing pattern. "
        "Propose recovery patterns. Output JSON only with key 'proposals'. "
        "Each proposal must contain: proposal_id, knowledge_type=pattern, action=create, target_id, object, rationale, confidence. "
        "Do not output edges. At least one recovery pattern proposal should be produced."
    )
    user_prompt = (
        f"Incident summary:\n{_dump(summary)}\n\n"
        f"Unlinked approved proposal:\n{_dump(target_proposal)}\n\n"
        f"Filtered pattern locate result:\n{_dump(pattern_locate_result)}\n\n"
        f"Recovery comment:\n{recovery_comment}\n\n"
        f"Rejected pattern review reasons:\n{_dump(rejected_pattern_reviews)}"
    )
    return system_prompt, user_prompt
