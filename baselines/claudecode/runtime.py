"""The module that runs Claude Code: one headless process per tick, behind the shim."""

import contextlib
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import baselines
from baselines.claudecode import events, shim
from baselines.claudecode.prompt import ACTION_FRAGMENT
from baselines.claudecode.settings import (
    KILL_GRACE_S,
    PHASE,
    PINNED_MODEL,
    TRACK,
    TURN_CALL_CAP,
    TURN_TOKEN_CAP,
    Settings,
    claude_argv,
    claude_binary,
    claude_environment,
    claude_home,
    gate_file,
    mcp_config,
    mcp_config_file,
    notes_dir,
    track_dir,
)
from baselines.common import turn
from baselines.common.gate import MappingGate
from baselines.common.tools import Session as HttpSession
from baselines.common.turn import ChatResult

logger = logging.getLogger("marathon.baselines.claudecode.runtime")

STDERR_TAIL_CHARS = 4000


def run_turn(settings: Settings, turn_number: int) -> int:
    for directory in (track_dir(settings), notes_dir(settings), claude_home(settings)):
        directory.mkdir(parents=True, exist_ok=True)
    binary = claude_binary()
    session = HttpSession(tool_url=settings.tool_url)
    gate = MappingGate()
    chat = ClaudeChat(settings, turn_number, gate, binary)
    return turn.run(
        settings,
        turn_number,
        plane=lambda name, arguments: session.call(name, arguments, incident_id=arguments.get("incident_id")),
        chat=chat,
        gate=gate,
        track=TRACK,
    )


class ClaudeChat:
    """One Claude Code process, one turn: the wake message in, the answer and its accounting out."""

    def __init__(self, settings: Settings, turn_number: int, gate: MappingGate, binary: str) -> None:
        self._settings = settings
        self._turn = turn_number
        self._gate = gate
        self._binary = binary

    def __call__(self, message: str) -> ChatResult:
        settings = self._settings
        started = time.monotonic()
        # The MCP shim runs in a process Claude Code starts; the gate reaches it through a file.
        self._gate.save(gate_file(settings))
        mcp_config_file(settings).write_text(
            json.dumps(
                mcp_config(settings, sys.executable, str(Path(baselines.__file__).resolve().parents[1])), indent=1
            )
        )
        meter = shim.Meter(TURN_TOKEN_CAP, TURN_CALL_CAP, deadline=started + settings.soft_s)
        server, url = shim.serve(meter, settings.proxy_url, PHASE, PINNED_MODEL, self._turn)
        turns_dir = track_dir(settings) / "turns"
        turns_dir.mkdir(exist_ok=True)
        stream_path = turns_dir / f"{self._turn:04d}.stream.jsonl"
        stderr_path = turns_dir / f"{self._turn:04d}.stderr.txt"
        lines: list[str] = []
        try:
            with stderr_path.open("w", encoding="utf-8") as stderr:
                process = subprocess.Popen(
                    claude_argv(settings, self._turn, ACTION_FRAGMENT, self._binary),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=stderr,
                    cwd=notes_dir(settings),
                    env=claude_environment(settings, url),
                    text=True,
                    start_new_session=True,
                )
                reader = threading.Thread(target=_read, args=(process.stdout, lines, stream_path), daemon=True)
                reader.start()
                assert process.stdin is not None
                process.stdin.write(message)
                process.stdin.close()
                exit_code = _wait(process, settings.soft_s - (time.monotonic() - started), meter)
                reader.join(5.0)
        finally:
            server.shutdown()
        self._reload_gate()
        transcript = events.read(lines)
        cap_hit = meter.cap_hit or ("iterations" if transcript.subtype == "error_max_turns" else None)
        details = {
            "session_id": transcript.session_id,
            "exit_code": exit_code,
            "result_subtype": transcript.subtype,
            "terminal_reason": transcript.terminal_reason,
            "api_error_status": transcript.api_error_status,
            "num_turns": transcript.num_turns,
            "tools_offered": transcript.tools,
            "mcp_servers": transcript.mcp_servers,
            "tool_events": transcript.tool_events,
            "model_calls": meter.log,
            "dropped_keys": dict(meter.dropped),
            "unexpected_requests": dict(meter.unexpected),
            "remaining_dollars": meter.remaining_dollars,
            "unreadable_lines": transcript.unreadable_lines,
            "stderr_tail": _tail(stderr_path),
            "notes": sorted(p.name for p in notes_dir(settings).iterdir()),
        }
        return ChatResult(transcript.text, meter.tokens_in, meter.tokens_out, meter.calls, cap_hit, details)

    def _reload_gate(self) -> None:
        """What the shim process accepted this turn, back into the adapter's gate."""
        seen = MappingGate.load(gate_file(self._settings))
        self._gate.published.update(seen.published)
        if seen.mapping:
            self._gate.mapping = seen.mapping
        self._gate.statuses.update(seen.statuses)


def _wait(process: subprocess.Popen, budget_s: float, meter: shim.Meter) -> int | None:
    """Claude Code's exit code, or None when the soft deadline passed and it had to be killed."""
    try:
        return process.wait(timeout=max(budget_s, 0.0))
    except subprocess.TimeoutExpired:
        meter.stop("deadline")
        logger.warning("the soft deadline passed; stopping Claude Code")
        _signal(process, signal.SIGTERM)
        try:
            process.wait(timeout=KILL_GRACE_S)
        except subprocess.TimeoutExpired:
            _signal(process, signal.SIGKILL)
            process.wait(timeout=KILL_GRACE_S)
        return None


def _signal(process: subprocess.Popen, signum: int) -> None:
    """The whole process group: Claude Code starts the MCP shim as a child of its own."""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signum)


def _read(stream, lines: list[str], path: Path) -> None:
    with path.open("w", encoding="utf-8") as record:
        for line in stream:
            lines.append(line)
            record.write(line)


def _tail(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-STDERR_TAIL_CHARS:]
    except OSError:
        return ""
