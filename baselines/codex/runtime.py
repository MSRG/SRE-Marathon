"""One Codex turn: the configuration written, the process run headless, its events read, the floor."""

import json
import logging
import os
import shutil
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from baselines.codex import config
from baselines.codex import meter as meters
from baselines.codex.prompt import AGENTS_MD
from baselines.codex.settings import PROXY_KEY_ENV, TRACK, codex_home, track_dir
from baselines.common import turn
from baselines.common.gate import GATE_FILE_ENV, LOG_FILE_ENV, MappingGate
from baselines.common.tools import Session
from baselines.common.turn import ChatResult
from baselines.common.xtrack import ContractError, Settings

logger = logging.getLogger("marathon.baselines.codex.runtime")

CODEX = "codex"
THREAD_FILE = "thread.json"
KILL_GRACE_S = 10.0


def run_turn(settings: Settings, turn_number: int) -> int:
    binary = shutil.which(CODEX)
    if binary is None:
        raise ContractError(f"{CODEX!r} is not on PATH; the image installs the pinned release binary")
    home, track = codex_home(settings), track_dir(settings)
    home.mkdir(parents=True, exist_ok=True)
    track.mkdir(exist_ok=True)
    (settings.workspace / "AGENTS.md").write_text(AGENTS_MD, encoding="utf-8")

    session = Session(tool_url=settings.tool_url)
    gate = MappingGate()
    chat = CodexChat(settings, gate, binary, turn_number)
    return turn.run(
        settings,
        turn_number,
        plane=lambda name, arguments: session.call(name, arguments, incident_id=arguments.get("incident_id")),
        chat=chat,
        gate=gate,
        track=TRACK,
    )


@dataclass
class Thread:
    """The Codex thread this run resumes, kept beside the adapter's state."""

    id: str | None = None

    @classmethod
    def load(cls, path: Path) -> "Thread":
        if not path.exists():
            return cls()
        try:
            return cls(id=json.loads(path.read_text(encoding="utf-8")).get("id") or None)
        except (OSError, json.JSONDecodeError, AttributeError):
            return cls()

    def save(self, path: Path) -> None:
        path.write_text(json.dumps({"id": self.id}), encoding="utf-8")


class CodexChat:
    """One `codex exec` invocation: the wake message in, the last message and its accounting out."""

    def __init__(self, settings: Settings, gate: MappingGate, binary: str, turn_number: int) -> None:
        self._settings = settings
        self._gate = gate
        self._binary = binary
        self._turn = turn_number

    def __call__(self, message: str) -> ChatResult:
        settings, track = self._settings, track_dir(self._settings)
        home = codex_home(settings)
        gate_file, shim_log = track / "gate.json", track / f"shim-{self._turn:04d}.jsonl"
        last_message = track / f"last-{self._turn:04d}.md"
        stderr_path = track / f"codex-{self._turn:04d}.stderr"
        self._gate.save(gate_file)

        meter = meters.Meter()
        forwarder, model_url = meters.serve(settings.proxy_url, meter)
        (home / "config.toml").write_text(
            config.render(
                model_url=f"{model_url}/v1",
                shim_env={
                    "MARATHON_MCP_URL": settings.mcp_url,
                    "MARATHON_TOOL_URL": settings.tool_url,
                    GATE_FILE_ENV: str(gate_file),
                    LOG_FILE_ENV: str(shim_log),
                    "PYTHONPATH": os.environ.get("PYTHONPATH", ""),
                },
            ),
            encoding="utf-8",
        )
        thread = Thread.load(track / THREAD_FILE)
        argv = [
            self._binary,
            "exec",
            "--json",
            "--skip-git-repo-check",
            "-C",
            str(settings.workspace),
            "-o",
            str(last_message),
        ]
        argv += ["resume", thread.id, message] if thread.id else [message]
        environment = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(settings.workspace),
            "CODEX_HOME": str(home),
            "LANG": "C.UTF-8",
            PROXY_KEY_ENV: "marathon-proxy",
        }

        started = time.time()
        events = Events()
        try:
            with stderr_path.open("wb") as stderr:
                process = subprocess.Popen(
                    argv,
                    cwd=settings.workspace,
                    env=environment,
                    # Codex reads a piped stdin to its end before starting; a closed one is read at once.
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=stderr,
                    text=True,
                    start_new_session=True,
                )
                deadline = threading.Timer(settings.soft_s, lambda: self._stop(process, meter, "deadline"))
                deadline.start()
                try:
                    for line in process.stdout or ():
                        events.read(line)
                        if meter.cap_hit and process.poll() is None:
                            self._stop(process, meter, meter.cap_hit)
                    process.wait()
                finally:
                    deadline.cancel()
        finally:
            forwarder.shutdown()

        resumed = thread.id is not None
        if events.thread_id:
            thread.id = events.thread_id
            thread.save(track / THREAD_FILE)
        # What Codex published through the shim mid-turn is the gate's now, so the floor republishes from it and the next turn's shim starts from it.
        shim_gate = MappingGate.load(gate_file)
        self._gate.published.update(shim_gate.published)
        self._gate.mapping, self._gate.statuses = shim_gate.mapping, shim_gate.statuses
        text = last_message.read_text(encoding="utf-8") if last_message.exists() else events.last_text
        details = {
            "thread_id": thread.id,
            "resumed": resumed and events.thread_id == thread.id,
            "exit_code": process.returncode,
            "elapsed_codex_s": round(time.time() - started, 3),
            "items": events.items,
            "model_calls": meter.log,
            "tool_calls": _shim_calls(shim_log),
            "codex_error": events.error,
        }
        return ChatResult(text, meter.tokens_in, meter.tokens_out, meter.calls, meter.cap_hit, details)

    @staticmethod
    def _stop(process: subprocess.Popen, meter: meters.Meter, reason: str) -> None:
        """End the turn: the cap or the deadline is spent."""
        meter.stop(reason)
        if process.poll() is not None:
            return
        logger.warning("stopping Codex: %s", reason)
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(KILL_GRACE_S)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            return


class Events:
    """What the JSON event stream of `codex exec --json` says: the thread, the items, the last words."""

    def __init__(self) -> None:
        self.thread_id: str | None = None
        self.items: list[dict] = []
        self.last_text = ""
        self.error: str | None = None

    def read(self, line: str) -> None:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return
        if not isinstance(event, dict):
            return
        kind = event.get("type")
        if kind == "thread.started":
            self.thread_id = str(event.get("thread_id") or "") or None
        elif kind == "item.completed":
            item = event.get("item") or {}
            kept = (
                ("type", "server", "tool", "status", "message")
                if item.get("type") == "error"
                else ("type", "server", "tool", "status")
            )
            self.items.append({key: item.get(key) for key in kept if key in item})
            if item.get("type") == "agent_message":
                self.last_text = str(item.get("text") or "")
        elif kind in ("turn.failed", "error"):
            error = event.get("error") if kind == "turn.failed" else event
            self.error = str((error or {}).get("message") or kind)


def _shim_calls(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
