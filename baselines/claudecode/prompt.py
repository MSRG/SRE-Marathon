"""What Claude Code is told about the benchmark, on top of its own system prompt."""

from baselines.claudecode.settings import MCP_SERVER
from baselines.common.prompt import CATEGORIES, STATUSES, rules, wake_message

__all__ = ["ACTION_FRAGMENT", "CATEGORIES", "STATUSES", "wake_message"]

ACTION_FRAGMENT = rules(
    session_note=(
        "Each turn is a fresh session; the wake message repeats what you published last turn, and the\n"
        "files in your working directory are your notes: write down what you learn there, and read them\n"
        f"back at the start of a turn. Nothing in that directory is scored. The `{MCP_SERVER}` tools (named\n"
        f"mcp__{MCP_SERVER}__<tool>) are the benchmark's tool plane; your file tools reach only your notes."
    ),
    context_note=(
        "Every model call re-sends your whole context, which is about 8,000 tokens before you start, so\n"
        "the token budget allows roughly a dozen calls per turn."
    ),
)
