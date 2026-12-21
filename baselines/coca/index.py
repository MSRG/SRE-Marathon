"""Phase III, failure-related code profiling: an index of methods, and the model choosing from it."""

import logging
from collections.abc import Sequence

from baselines.coca import prompts
from baselines.coca.methods import Method
from baselines.coca.paths import ExecutionPath
from baselines.common.tools import Session

logger = logging.getLogger("marathon.baselines.coca.index")

DOC_CHARS = 400
BODY_CHARS = 3_000
CODE_CHARS = 12_000
"""What one method's comment, one method's body, and all the chosen bodies together may cost the RCA prompt."""


def indexed(paths: Sequence[ExecutionPath]) -> list[Method]:
    """Each method on the paths, once, in the order the paths reach it."""
    return list(dict.fromkeys(method for path in paths for method in path.methods))


def entry(method: Method) -> tuple[str, str]:
    """One index entry: the signature with where it lives, and the documentation comment."""
    return f"{method.signature} in {method.service}:{method.path}", method.doc[:DOC_CHARS]


def select_methods(report: str, paths: Sequence[ExecutionPath], session: Session) -> list[Method] | None:
    """The methods the model wants read in full."""
    methods = indexed(paths)
    if not methods:
        return []
    prompt = prompts.code_prompt(report, [path.render() for path in paths], [entry(method) for method in methods])
    logger.info("%d method(s) indexed, in a code prompt of %d characters", len(methods), len(prompt))
    answer = session.ask([{"role": "user", "content": prompt}], phase="diagnose")
    if answer.error:
        logger.warning("the model did not answer the code prompt: %s", answer.error)
        return None
    returned = _squashed(answer.text)
    return [method for method in methods if _squashed(method.signature) in returned]


def snippets(chosen: Sequence[Method]) -> list[str]:
    """The chosen methods' code, each under its label, within the prompt's bounds."""
    cut: list[str] = []
    for method in chosen:
        snippet = f"{method.label} (lines {method.start}-{method.end})\n{method.body[:BODY_CHARS]}"
        if sum(map(len, cut)) + len(snippet) > CODE_CHARS:
            break
        cut.append(snippet)
    return cut


def _squashed(text: str) -> str:
    return "".join(text.split()).casefold()
