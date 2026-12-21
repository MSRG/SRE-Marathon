"""Codex's configuration file, rendered every turn from the harness's contract."""

import json

from baselines.codex.settings import COMPACT_AT, CONTEXT_WINDOW, MODEL, PROXY_KEY_ENV

SHIM_MODULE = "baselines.common.mcp_shim"


def render(*, model_url: str, shim_env: dict[str, str]) -> str:
    """The whole of `config.toml`."""
    lines = [
        f"model = {_s(MODEL)}",
        'model_provider = "marathon"',
        f"model_context_window = {CONTEXT_WINDOW}",
        f"model_auto_compact_token_limit = {COMPACT_AT}",
        'approval_policy = "never"',
        'sandbox_mode = "read-only"',
        'web_search = "disabled"',
        "check_for_update_on_startup = false",
        "",
        # Codex's own tools beyond the shell: none of them is part of the roster, and the multi-agent ones would be a second budget.
        "[features]",
        "shell_tool = false",
        "goals = false",
        "view_image = false",
        "sleep_tool = false",
        "",
        "[agents]",
        "enabled = false",
        "",
        "[tools.experimental_request_user_input]",
        "enabled = false",
        "",
        "[analytics]",
        "enabled = false",
        "",
        "[otel]",
        'exporter = "none"',
        "",
        "[model_providers.marathon]",
        'name = "SRE-Marathon metering proxy"',
        f"base_url = {_s(model_url)}",
        f"env_key = {_s(PROXY_KEY_ENV)}",
        'wire_api = "responses"',
        "request_max_retries = 0",
        "stream_max_retries = 0",
        "",
        "[mcp_servers.marathon]",
        'command = "python"',
        f'args = ["-m", {_s(SHIM_MODULE)}]',
        # Codex asks a human before an MCP tool it cannot read as read-only, and under an approval policy of "never" that is a refusal.
        'default_tools_approval_mode = "approve"',
        "startup_timeout_sec = 60",
        "tool_timeout_sec = 120",
        "",
        "[mcp_servers.marathon.env]",
        *(f"{name} = {_s(value)}" for name, value in sorted(shim_env.items())),
        "",
    ]
    return "\n".join(lines)


def _s(value: str) -> str:
    """A TOML basic string."""
    return json.dumps(value)
