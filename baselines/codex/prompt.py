"""What Codex is told about the benchmark, on top of its own system prompt."""

from baselines.common.prompt import rules

AGENTS_MD = rules(
    session_note=(
        "Each turn resumes your previous thread, so your earlier reasoning and tool results are "
        "already in your context; the wake message repeats what you published last turn. Your "
        "tools are the ones on the MCP server named marathon, and nothing else: there is no shell "
        "and no file to edit, and the working directory holds only these instructions."
    ),
    context_note=(
        "Every model call re-sends your whole thread, which starts near 9,000 tokens, grows with "
        "every tool result, and is compacted when it gets long, so the token budget allows about "
        "fifteen calls per turn. A turn cut off at the cap ends without its handoff and publishes "
        "nothing: make incident_report with your mapping your first tool call, not get_alerts, "
        "and write the handoff block by your tenth call. Keep tool results small and do not "
        "re-read what you already know."
    ),
)
