"""COCA's answer, read into the fields a root-cause claim in this benchmark is scored on."""

import json
import logging
from collections.abc import Collection, Mapping, Sequence

from baselines.lifecycle import Diagnosis

logger = logging.getLogger("marathon.baselines.coca.claims")

ALTERNATES = 2
"""How many runner-up components become alternates."""

NARRATIVE_CHARS = 600

_DECODER = json.JSONDecoder()


def diagnosis_of(text: str, categories: Sequence[str], workloads: Collection[str], own: str | None) -> Diagnosis | None:
    """The claim this answer makes, or None if no claim can be made of it."""
    answer = _load(text)
    if answer is None:
        logger.info("the RCA answer carried no JSON object with components")
        return None
    category = answer.get("category")
    ranked = answer.get("components")
    known = {name.casefold(): name for name in workloads}
    named = (_workload(part, known) for part in ranked if isinstance(part, str)) if isinstance(ranked, list) else ()
    components = list(dict.fromkeys(name for name in named if name)) or ([own] if own else [])
    if not components or category not in categories:
        logger.info("the RCA answer named %d known workload(s) and the category %r", len(components), category)
        return None
    summary = answer.get("summary")
    return Diagnosis(
        services=(components[0],),
        category=category,
        artifact=_reference(answer.get("artifact"), components[0]),
        narrative=summary[:NARRATIVE_CHARS] if isinstance(summary, str) else "",
        alternates=tuple(
            Diagnosis(services=(other,), category=category, artifact=_reference(None, other))
            for other in components[1 : 1 + ALTERNATES]
        ),
    )


def _workload(component: str, known: Mapping[str, str]) -> str | None:
    """The known workload this component means: its first word, without `deployment/`, whatever its case."""
    words = component.casefold().strip().removeprefix("deployment/").split()
    return known.get(words[0]) if words else None


def _reference(artifact: object, service: str) -> str:
    """The artifact as a reference."""
    if (
        isinstance(artifact, str)
        and artifact.strip()
        and not any(character.isspace() for character in artifact.strip())
    ):
        return artifact.strip()
    return f"deployment/{service}"


def _load(text: str) -> dict | None:
    """The first JSON object in the text that has `components`, whatever the model wrapped it in."""
    for start, character in enumerate(text or ""):
        if character != "{":
            continue
        try:
            document, _end = _DECODER.raw_decode(text, start)
        except json.JSONDecodeError:
            continue
        if isinstance(document, dict) and "components" in document:
            return document
    return None
