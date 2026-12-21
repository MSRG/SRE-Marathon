"""ORBIT runtime settings at the harness opacity boundary."""

import os
import re
from dataclasses import dataclass
from pathlib import Path

from baselines.common.workspace import workspace_path

ENV_KEY_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _strip_quotes(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def _parse_env_line(line):
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    if line.startswith("export "):
        line = line[len("export ") :].strip()
    if "=" not in line:
        raise ValueError(f"invalid .env line: {line}")
    name, value = line.split("=", 1)
    name = name.strip()
    if not ENV_KEY_PATTERN.match(name):
        raise ValueError(f"invalid .env variable name: {name}")
    return name, _strip_quotes(value)


def find_project_env(start):
    current = Path(start).resolve()
    if current.is_file():
        current = current.parent
    for path in (current, *current.parents):
        env_path = path / ".env"
        if env_path.exists():
            return env_path
    return None


def load_project_env(start: str | Path, override: bool = False) -> dict[str, str]:
    """Load the nearest ``.env`` file into ``os.environ``."""
    env_path = find_project_env(start)
    if env_path is None:
        return {}
    loaded = {}
    for line in env_path.read_text(encoding="utf-8").splitlines():
        parsed = _parse_env_line(line)
        if parsed is None:
            continue
        name, value = parsed
        loaded[name] = value
        if override or name not in os.environ:
            os.environ[name] = value
    return loaded


def provider_env(name: str | tuple[str, ...], default: str = "") -> str:
    """Return the first non-empty provider variable from one or more names."""
    names = (name,) if isinstance(name, str) else name
    for env_name in names:
        value = os.environ.get(env_name)
        if value:
            return value
    return default


def _env_int(name: str, default: int) -> int:
    raw_value = provider_env(name, str(default))
    try:
        return int(raw_value)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw_value!r}") from exc


def _env_float(name: str, default: float) -> float:
    raw_value = provider_env(name, str(default))
    try:
        return float(raw_value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, got {raw_value!r}") from exc


def _env_bool(name: str, default: bool) -> bool:
    raw = provider_env(name, "true" if default else "false").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean, got {raw!r}")


@dataclass(frozen=True)
class OrbitSettings:
    """Configuration shared by the ORBIT CLI and runtime."""

    proxy_url: str
    model_timeout_seconds: int
    mcp_url: str
    """The harness's MCP surface, injected as ``MARATHON_MCP_URL``."""
    workspace: Path
    tick_interval_seconds: int
    soft_deadline_seconds: int
    hard_deadline_seconds: int
    max_model_steps: int
    max_tool_calls: int
    max_mutations: int
    max_tokens: int
    max_dollars: float = 20.0
    max_subagent_steps: int = 40
    memory_mode: str = "full"
    frozen_charter: bool = False
    delegation_enabled: bool = True
    wipe_memory: bool = False
    run_id: str = "orbit-local"

    def __post_init__(self) -> None:
        positive_values = {
            "model_timeout_seconds": self.model_timeout_seconds,
            "tick_interval_seconds": self.tick_interval_seconds,
            "soft_deadline_seconds": self.soft_deadline_seconds,
            "hard_deadline_seconds": self.hard_deadline_seconds,
            "max_model_steps": self.max_model_steps,
            "max_tool_calls": self.max_tool_calls,
            "max_tokens": self.max_tokens,
            "max_dollars": self.max_dollars,
            "max_subagent_steps": self.max_subagent_steps,
        }
        for name, value in positive_values.items():
            if value <= 0:
                raise ValueError(f"{name} must be greater than zero")
        if self.max_mutations < 0:
            raise ValueError("max_mutations must not be negative")
        if not self.proxy_url.strip():
            raise ValueError("MARATHON_PROXY_URL must be set; ORBIT never falls back to a provider endpoint")
        if not self.mcp_url.strip():
            raise ValueError("MARATHON_MCP_URL must be set; the harness injects it for each episode")
        if self.soft_deadline_seconds >= self.hard_deadline_seconds:
            raise ValueError("soft_deadline_seconds must be less than hard_deadline_seconds")
        if not self.run_id.strip():
            raise ValueError("run_id must not be empty")
        if self.memory_mode not in {"off", "read-only", "episodic", "full"}:
            raise ValueError("ORBIT_MEMORY_MODE must be off, read-only, episodic, or full")


MINIMUM_HARD_DEADLINE_S = 30
"""Below this a turn cannot finish even one model call, so the derivation stops here."""

SHUTDOWN_MARGIN_S = 10
"""Seconds left between ORBIT's own hard deadline and the harness's kill, for the closing publish."""

SOFT_DEADLINE_FRACTION = 0.6
"""Where ORBIT stops starting new work and begins closing out, as a share of its hard deadline."""


def _derived_deadlines(turn_timeout_s: float) -> tuple[int, int, int]:
    """(soft, hard, model timeout) for a turn the harness will kill at ``turn_timeout_s``."""
    hard = max(MINIMUM_HARD_DEADLINE_S, int(turn_timeout_s) - SHUTDOWN_MARGIN_S)
    soft = max(15, int(SOFT_DEADLINE_FRACTION * hard))
    return soft, hard, max(10, hard - soft)


def load_settings() -> OrbitSettings:
    """Build settings solely from the contract the harness hands the agent."""
    soft, hard, model = _derived_deadlines(_env_float("MARATHON_TURN_TIMEOUT_S", 900.0))
    return OrbitSettings(
        proxy_url=provider_env("MARATHON_PROXY_URL").strip().rstrip("/"),
        model_timeout_seconds=min(_env_int("ORBIT_MODEL_TIMEOUT_SECONDS", 300), model),
        mcp_url=provider_env("MARATHON_MCP_URL").strip(),
        workspace=workspace_path(),
        tick_interval_seconds=_env_int(
            "ORBIT_TICK_INTERVAL_SECONDS", int(_env_float("MARATHON_TICK_INTERVAL_S", 300.0))
        ),
        soft_deadline_seconds=_env_int("ORBIT_SOFT_DEADLINE_SECONDS", soft),
        hard_deadline_seconds=_env_int("ORBIT_HARD_DEADLINE_SECONDS", hard),
        max_model_steps=_env_int("ORBIT_MAX_MODEL_STEPS", 10),
        max_tool_calls=_env_int("ORBIT_MAX_TOOL_CALLS", 100),
        max_mutations=_env_int("ORBIT_MAX_MUTATIONS", 30),
        max_tokens=_env_int("ORBIT_MAX_TOKENS", 150_000),
        max_dollars=_env_float("MARATHON_DOLLAR_BUDGET", 20.0),
        max_subagent_steps=_env_int("MARATHON_SUBAGENT_STEP_BUDGET", 40),
        memory_mode=provider_env("ORBIT_MEMORY_MODE", "full"),
        frozen_charter=_env_bool("ORBIT_FROZEN_CHARTER", False),
        delegation_enabled=not _env_bool("ORBIT_NO_DELEGATION", False),
        wipe_memory=_env_bool("ORBIT_MEMORY_WIPE", False),
        run_id=provider_env("ORBIT_RUN_ID", "orbit-local").strip(),
    )
