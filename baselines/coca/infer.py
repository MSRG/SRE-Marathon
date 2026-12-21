"""Phase IV, root cause inference: five similar solved reports, and the one call that diagnoses."""

import json
import logging
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from baselines import lifecycle
from baselines.coca import claims, prompts
from baselines.coca.paths import ExecutionPath
from baselines.common.tools import Session
from baselines.lifecycle import Diagnosis
from baselines.rag.bm25 import Index

logger = logging.getLogger("marathon.baselines.coca.infer")

EXAMPLES = 5
"""The paper's number of in-context examples."""

EXAMPLE_CHARS = 1_500
"""How much of a solved report is kept."""


@dataclass(frozen=True)
class SolvedReport:
    """One earlier incident of this run: its report, and what this agent published about it."""

    incident_id: str
    report: str
    diagnosis: dict[str, object]


def examples_for(report: str, incident_id: str, solved: Sequence[SolvedReport]) -> list[SolvedReport]:
    """The solved reports most like this one by BM25, best first, at most five."""
    others = [earlier for earlier in solved if earlier.incident_id != incident_id]
    ranked = Index.build([earlier.report for earlier in others]).rank(report, EXAMPLES)
    return [others[position] for position, _score in ranked]


def infer(
    report: str,
    paths: Sequence[ExecutionPath],
    snippets: Sequence[str],
    examples: Sequence[SolvedReport],
    workloads: Collection[str],
    own: str | None,
    session: Session,
) -> Diagnosis | None:
    """One RCA call."""
    categories, artifact_grammar = lifecycle.rca_vocabulary(session)
    shown = [
        f"{earlier.report}\nDiagnosis result: {json.dumps(earlier.diagnosis, sort_keys=True)}" for earlier in examples
    ]
    prompt = prompts.rca_prompt(
        report, [path.render() for path in paths], snippets, shown, categories, artifact_grammar
    )
    logger.info("an RCA prompt of %d characters, with %d example(s)", len(prompt), len(shown))
    answer = session.ask([{"role": "user", "content": prompt}], phase="diagnose")
    if answer.error:
        logger.warning("the model did not answer the RCA prompt: %s", answer.error)
        return None
    return claims.diagnosis_of(answer.text, categories, workloads, own)
