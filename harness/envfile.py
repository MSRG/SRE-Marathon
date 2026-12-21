"""Read a ``.env`` file into the environment, for the processes that are allowed to hold secrets.

The provider credential belongs to the processes that call a model, such as the harness, which
meters the agent's calls. So this is called from ``harness.__main__`` and never at import time. A test that imported a module could otherwise pick up
a real credential and start making paid calls.

An already-exported variable always wins, so a shell that sets a different region or model does not
have to edit the file to be obeyed.
"""

import logging
import os
from pathlib import Path

logger = logging.getLogger("marathon.harness.envfile")


def read_env_file(path: Path) -> dict[str, str]:
    """Parse ``KEY=value`` lines."""
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        key = key.strip().removeprefix("export ").strip()
        if not key.isidentifier():
            logger.warning("%s: ignoring a line whose name is not a variable name: %r", path, key)
            continue
        values[key] = _parse_value(value)
    return values


def _parse_value(raw: str) -> str:
    """Take the value, dropping an unquoted `` # comment``.

    A quoted value keeps a ``#`` that sits inside the quotes. ``KEY="abc" # note``
    keeps ``abc``; ``KEY="abc # note"`` keeps ``abc # note``.
    """
    value = raw.strip()
    if value[:1] in "\"'":
        quote = value[0]
        end = value.find(quote, 1)
        if end != -1:
            return value[1:end]
        return value
    comment = value.find(" #")
    if comment != -1:
        value = value[:comment].rstrip()
    return value


def export_env_file(path: Path = Path(".env")) -> tuple[str, ...]:
    """Export what the file defines and is not already set."""
    if not path.is_file():
        return ()
    exported = []
    for key, value in read_env_file(path).items():
        if key not in os.environ:
            os.environ[key] = value
            exported.append(key)
    if exported:
        logger.info("loaded %d variable(s) from %s: %s", len(exported), path, ", ".join(exported))
    return tuple(exported)
