"""Every prompt and every completion, written beside the bundle for a human to read.

Nothing here is scored, and nothing here can be. The file lives outside the bundle directory, so
it is not merely absent from the seal — `scoring/bundle.py` opens files by name under the bundle
root and never enumerates a directory, so there is no path by which the scorer could reach it.

It is deliberately not a `Record`. Routing it through `Recorder.append` would give it a versioned
schema under `scoring/schema/` and say it was part of the bundle, which is the opposite of what
it is.
"""

import json
import logging
import threading
from pathlib import Path

logger = logging.getLogger("marathon.harness.trajectory")

SUFFIX = ".trajectory.jsonl"


def path_beside(bundle_dir: Path) -> Path:
    """Where a bundle's trajectory lives: beside the directory, never a file inside it."""
    return bundle_dir.parent / f"{bundle_dir.name}{SUFFIX}"


class TrajectoryLog:
    """An append-only JSONL file, one line per model call."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path

    def write(self, entry: dict) -> None:
        """Append one call."""
        line = json.dumps(entry, default=str)
        try:
            with self._lock, self._path.open("a", encoding="utf-8") as handle:
                handle.write(f"{line}\n")
        except OSError as exc:
            logger.warning("the trajectory line could not be written: %s", exc)
