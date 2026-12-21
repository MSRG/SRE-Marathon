"""COCA's two prompts: the text the paper prints, and the completion that is ours."""

from collections.abc import Sequence

CODE_INSTRUCTION = (
    "Please review the issue report and its execution paths, then identify and return the method "
    "signature that requires detailed review for further diagnosis of the issue report."
)
"""Fig. 6, the code prompt, as printed."""

CODE_COMPLETION = (
    " Return each signature you choose on a line of its own, copied exactly from between the angle "
    "brackets under Code Indexes, and return nothing else."
)
"""Ours."""

RCA_INSTRUCTION = (
    "Please infer, localize and summarize the root cause of above input for further issue solving. "
    "Specifically, You have two tasks: root cause"
)
"""Fig. 6, the RCA prompt, as printed, up to the ellipsis."""

RCA_COMPLETION = (
    " summarization and root cause localization. For the first, summarize the root cause in one or "
    "two sentences. For the second, rank the services most likely to hold the root cause, the most "
    "likely first, and name at most three, each by its workload name alone. A log line listed as "
    "having no logging statement found may come from code that differs from the readable source, "
    "or from a library.\n"
    "Reply with ONE JSON object and nothing else, no prose and no code fence:\n"
    '{"summary": "...", "components": ["service", "..."], "category": "...", "artifact": "..."}\n'
)
"""Ours, from \"summarization\" on."""

NOTHING = "(none)"


def code_prompt(report: str, paths: Sequence[str], index: Sequence[tuple[str, str]]) -> str:
    """Fig. 6's code prompt: instruction, issue report, execution paths, code indexes."""
    entries = [f"Signature: <{signature}>\nDocs: {doc or NOTHING}" for signature, doc in index]
    return _sections(
        ("Instruction", CODE_INSTRUCTION + CODE_COMPLETION),
        ("Issue Report", report),
        ("Execution Paths", "\n".join(paths) or NOTHING),
        ("Code Indexes", "\n".join(entries) or NOTHING),
    )


def rca_prompt(
    report: str,
    paths: Sequence[str],
    snippets: Sequence[str],
    examples: Sequence[str],
    categories: Sequence[str],
    artifact_grammar: str,
) -> str:
    """Fig. 6's RCA prompt: instruction, issue report, execution paths, code snippets, historical issues."""
    vocabulary = f"category is one of: {', '.join(categories)}.\nartifact is {artifact_grammar}."
    return _sections(
        ("Instruction", RCA_INSTRUCTION + RCA_COMPLETION + vocabulary),
        ("Issue Report", report),
        ("Execution Paths", "\n".join(paths) or NOTHING),
        ("Code Snippets", "\n\n".join(snippets) or NOTHING),
        ("Historical Issues", "\n\n".join(examples) or NOTHING),
    )


def _sections(*sections: tuple[str, str]) -> str:
    return "\n".join(f"{title}:\n{text}" for title, text in sections)
