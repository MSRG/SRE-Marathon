"""What the adapter tells Claude Code, derived from what the harness told the adapter."""

import os
import shutil
import uuid
from pathlib import Path

from baselines.common.gate import GATE_FILE_ENV
from baselines.common.xtrack import TURN_ITERATION_CAP, TURN_TOKEN_CAP, ContractError, Settings

TRACK = "x5"
TURN_CALL_CAP = TURN_ITERATION_CAP
"""Shared model-call cap, also passed to Claude Code as --max-turns."""
KILL_GRACE_S = 10.0
"""How long a cancelled Claude Code process is given to exit on SIGTERM before SIGKILL."""

FILE_TOOLS = ("Read", "Write", "Edit", "Glob", "Grep")
"""Claude Code's built-in tools the row keeps: the ones that read and write files, confined by `--restricted` to the working directory, which is the notes directory."""
MCP_SERVER = "marathon"
"""The MCP server name, so the harness's tools appear to Claude Code as `mcp__marathon__<name>`."""
PINNED_MODEL = "marathon-pinned"
"""What Claude Code is told the model is called."""
PHASE = "x5"

__all__ = ["TURN_TOKEN_CAP", "TURN_CALL_CAP", "Settings", "ContractError"]


def track_dir(settings: Settings) -> Path:
    return settings.workspace / TRACK


def notes_dir(settings: Settings) -> Path:
    """Claude Code's working directory: the only place its file tools reach, and its memory."""
    return settings.workspace / "notes"


def claude_home(settings: Settings) -> Path:
    """`CLAUDE_CONFIG_DIR`: settings, session transcripts, and whatever else Claude Code keeps."""
    return settings.workspace / "claude-home"


def gate_file(settings: Settings) -> Path:
    return track_dir(settings) / "gate.json"


def mcp_config_file(settings: Settings) -> Path:
    return track_dir(settings) / "mcp.json"


def session_id(settings: Settings, turn: int) -> str:
    """One session per turn, named so a transcript can be found from the run and the turn."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{settings.workspace}#{turn}"))


def claude_binary() -> str:
    found = shutil.which("claude")
    if not found:
        raise ContractError("the claude binary is not on PATH; the agent image installs the pinned release")
    return found


def claude_argv(settings: Settings, turn: int, fragment: str, binary: str) -> list[str]:
    """One headless invocation."""
    return [
        binary,
        "--print",
        "--verbose",
        "--output-format",
        "stream-json",
        "--restricted",
        "--tools",
        ",".join(FILE_TOOLS),
        "--permission-mode",
        "acceptEdits",
        "--permission-prompts",
        "none",
        "--allowedTools",
        f"mcp__{MCP_SERVER}",
        "--mcp-config",
        str(mcp_config_file(settings)),
        "--strict-mcp-config",
        "--max-turns",
        str(TURN_CALL_CAP),
        "--model",
        PINNED_MODEL,
        "--append-system-prompt",
        fragment,
        "--session-id",
        session_id(settings, turn),
    ]


def claude_environment(settings: Settings, shim_url: str) -> dict[str, str]:
    """Claude Code's variables, derived from the harness's."""
    return {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": str(settings.workspace),
        "TERM": "dumb",
        "NO_COLOR": "1",
        # The shim is the only model endpoint; the key only has to be non-empty.
        "ANTHROPIC_BASE_URL": shim_url,
        "ANTHROPIC_API_KEY": "marathon-proxy",
        "ANTHROPIC_MODEL": PINNED_MODEL,
        "ANTHROPIC_SMALL_FAST_MODEL": PINNED_MODEL,
        "CLAUDE_CONFIG_DIR": str(claude_home(settings)),
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_AUTOUPDATER": "1",
        "DISABLE_TELEMETRY": "1",
        "DISABLE_ERROR_REPORTING": "1",
        "DISABLE_BUG_COMMAND": "1",
        # Caching hints and thinking blocks are shapes the proxy refuses; off at the source.
        "DISABLE_PROMPT_CACHING": "1",
        "CLAUDE_CODE_DISABLE_THINKING": "1",
        "MAX_THINKING_TOKENS": "0",
        "CLAUDE_CODE_MAX_RETRIES": "2",
        "API_TIMEOUT_MS": "200000",
    }


def mcp_config(settings: Settings, python: str, pythonpath: str) -> dict:
    """The one MCP server Claude Code may start: the shared roster shim, fed what it needs."""
    return {
        "mcpServers": {
            MCP_SERVER: {
                "type": "stdio",
                "command": python,
                "args": ["-m", "baselines.common.mcp_shim"],
                "env": {
                    "MARATHON_MCP_URL": settings.mcp_url,
                    "MARATHON_TOOL_URL": settings.tool_url,
                    GATE_FILE_ENV: str(gate_file(settings)),
                    "PYTHONPATH": pythonpath,
                },
            }
        }
    }
