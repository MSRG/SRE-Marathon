"""From OpsMem's report to the root-cause claim this benchmark scores."""

import logging
import re

from baselines import lifecycle
from baselines.common.tools import Session
from baselines.opsmem import prompts

logger = logging.getLogger("marathon.baselines.opsmem.claims")

MAX_ALTERNATES = 2
"""The second and third hypotheses at the frontier's level, which is as many as the scorer reads."""

_NAME = r"[a-z0-9]([a-z0-9-]*[a-z0-9])?"
_SERVICE = re.compile(_NAME)
_ARTIFACTS = (
    re.compile(rf"deployment/{_NAME}(:[A-Za-z0-9._-]+)?"),
    re.compile(rf"configmap/{_NAME}:[A-Za-z0-9._-]+"),
    re.compile(r"patch:[A-Z0-9]+(-[A-Z0-9]+)*"),
    re.compile(r"chaos:otel\.[A-Za-z0-9]+"),
)
"""The four forms of the artifact grammar in the roster's `incident_report` schema."""


def claim_rules(session: Session) -> str:
    """The block added to the report-or-refine prompt, with the roster's own vocabulary in it."""
    categories, artifact = lifecycle.rca_vocabulary(session)
    return prompts.CLAIM_RULES.format(categories=", ".join(categories), artifact=artifact)


def diagnosis_from(
    answer: dict, categories: list[str], committed: bool, workload: str | None = None
) -> lifecycle.Diagnosis | None:
    """The claim in a report-or-refine answer, or None when it carries none worth publishing."""
    fields = _fields(answer.get("claim"), categories, workload)
    if fields is None:
        return None
    alternates = answer.get("alternates") if isinstance(answer.get("alternates"), list) else []
    runners_up = [other for other in (_fields(item, categories, None) for item in alternates) if other is not None]
    return lifecycle.Diagnosis(
        *fields,
        narrative=str(answer.get("answer") or "").strip(),
        committed=committed,
        alternates=tuple(lifecycle.Diagnosis(*other) for other in runners_up[:MAX_ALTERNATES]),
    )


def encode(diagnosis: lifecycle.Diagnosis) -> dict:
    """A diagnosis as the case file holds it until the guard has answered."""
    return {
        "services": list(diagnosis.services),
        "category": diagnosis.category,
        "artifact": diagnosis.artifact,
        "narrative": diagnosis.narrative,
        "committed": diagnosis.committed,
        "alternates": [[list(other.services), other.category, other.artifact] for other in diagnosis.alternates],
    }


def decode(held: dict) -> lifecycle.Diagnosis:
    return lifecycle.Diagnosis(
        services=tuple(held["services"]),
        category=held["category"],
        artifact=held["artifact"],
        narrative=held["narrative"],
        committed=held["committed"],
        alternates=tuple(
            lifecycle.Diagnosis(tuple(names), category, artifact) for names, category, artifact in held["alternates"]
        ),
    )


def _fields(raw: object, categories: list[str], workload: str | None) -> tuple[tuple[str, ...], str, str] | None:
    if not isinstance(raw, dict):
        return None
    services = raw.get("services") if isinstance(raw.get("services"), list) else []
    folded = [str(name).strip().casefold().removeprefix("deployment/") for name in services]
    names = tuple(dict.fromkeys(name for name in folded if _SERVICE.fullmatch(name)))
    category, artifact = str(raw.get("category") or "").strip(), str(raw.get("artifact") or "").strip()
    if not any(form.fullmatch(artifact) for form in _ARTIFACTS):
        artifact = f"deployment/{workload}" if workload else ""
    names = names or ((workload,) if workload else ())
    if not names or category not in categories or not artifact:
        logger.info("not a claim: it needs workload names, a listed category and an artifact reference: %s", raw)
        return None
    return names, category, artifact
