"""What OpenSRE is told about the benchmark, on top of its own system prompt."""

from baselines.common.prompt import rules

ACTION_FRAGMENT = rules(
    session_note=(
        "Each turn is a fresh session; the wake message repeats what you published last turn, and "
        "your memory notes carry across turns."
    ),
    context_note=(
        "Every model call re-sends your whole context, which is about 14,000 tokens before you "
        "start, so the token budget allows roughly ten calls per turn."
    ),
)
