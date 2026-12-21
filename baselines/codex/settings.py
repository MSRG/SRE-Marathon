"""What the adapter tells Codex, derived from what the harness told the adapter."""

from pathlib import Path

from baselines.common.xtrack import Settings

TRACK = "x4"
MODEL = "marathon-pinned"
"""The slug Codex is told."""
CONTEXT_WINDOW = 256_000
"""Kimi K2.5's window, so Codex's own context accounting is about the model it is actually on."""
COMPACT_AT = 120_000
"""Where Codex compacts a long thread, below the window so a resumed thread never fails on size."""
PROXY_KEY_ENV = "MARATHON_PROXY_KEY"
"""Codex refuses a provider whose key variable is empty; the proxy ignores the value."""


def codex_home(settings: Settings) -> Path:
    """Codex's state directory, inside the run's workspace so it travels with the run."""
    return settings.workspace / "codex-home"


def track_dir(settings: Settings) -> Path:
    return settings.workspace / TRACK
