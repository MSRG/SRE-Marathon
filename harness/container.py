"""Run an agent turn in a container with an explicit environment."""

import logging
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path

from harness.config import AgentSpec

logger = logging.getLogger("marathon.harness.container")

WORKSPACE_MOUNT = "/workspace"
"""Where the run's workspace appears inside the container."""


def container_name(run_id: str, tick: int) -> str:
    """One name per turn, so a kill signals this turn's container and no other run's."""
    return f"marathon-agent-{run_id}-t{tick}"


def command_for(spec: AgentSpec, environment: dict[str, str], workspace: Path, tick: int, name: str) -> list[str]:
    """The ``docker run`` argv for one turn."""
    passed = {**environment, "MARATHON_WORKSPACE": WORKSPACE_MOUNT}
    variables = [argument for name_, value in sorted(passed.items()) for argument in ("-e", f"{name_}={value}")]
    # Docker reads a relative source as the name of a *named volume*, not as a host directory, and refuses one containing `/`.
    source = Path(workspace).resolve()
    return [
        "docker",
        "run",
        "--rm",
        "--name",
        name,
        # The three harness servers bind loopback, so the agent reaches them the same way a host subprocess did.
        "--network",
        "host",
        "--volume",
        f"{source}:{WORKSPACE_MOUNT}",
        *variables,
        spec.image,
        *spec.command,
        "--turn",
        str(tick),
    ]


def kill(name: str) -> None:
    """Stop a turn's container, and return only once it has actually stopped."""
    _docker("kill", name)
    _docker("wait", name)


LAUNCH_PROBE_TIMEOUT_S = 60
"""How long the pre-injection import check may take. Image pulls are refused, so this is a start."""


def module_of(command: Sequence[str]) -> str | None:
    """The module named by ``python -m <module>``, if this command is one."""
    try:
        index = list(command).index("-m")
    except ValueError:
        return None
    if index + 1 >= len(command):
        return None
    return command[index + 1]


def launch_probe_argv(image: str, command: Sequence[str]) -> list[str]:
    """A ``docker run`` that exits 0 only when this image can start ``command``.

    A ``python -m`` command must import that module. Any other argv is checked by
    asking the image whether ``command[0]`` is on ``PATH``. ``--pull never`` keeps
    a missing local image from turning into a registry download.
    """
    if not command:
        raise ValueError("agent command is empty")
    module = module_of(command)
    executable = command[0]
    if module and executable in {"python", "python3"}:
        code = "import importlib, sys; importlib.import_module(sys.argv[1])"
        inner = [executable, "-c", code, module]
    else:
        inner = ["sh", "-c", 'command -v "$1" >/dev/null', "probe", executable]
    return ["docker", "run", "--rm", "--network", "none", "--pull", "never", image, *inner]


def probe_host_launch(command: Sequence[str]) -> str | None:
    """Why this command cannot start on the host, or None when its executable is present.

    A ``python -m`` command must also import. ``uv run`` is checked only for ``uv``
    itself: the host environment is the one ``uv`` would build, and importing
    through a second interpreter would not be the process the episode runs.
    """
    if not command:
        return "agent command is empty"
    executable = command[0]
    if shutil.which(executable) is None:
        return f"{executable} not found on PATH"
    module = module_of(command)
    if not module or executable not in {"python", "python3"}:
        return None
    try:
        completed = subprocess.run(
            [executable, "-c", "import importlib, sys; importlib.import_module(sys.argv[1])", module],
            capture_output=True,
            text=True,
            check=False,
            timeout=LAUNCH_PROBE_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return f"import of {module} timed out after {LAUNCH_PROBE_TIMEOUT_S:.0f}s"
    if completed.returncode == 0:
        return None
    detail = (completed.stderr or completed.stdout or "").strip()
    tail = detail.splitlines()[-1] if detail else "no output"
    return f"exit {completed.returncode}: {tail}"


def probe_agent_launch(command: Sequence[str], image: str | None) -> str | None:
    """Why this agent cannot start, or None when the pre-injection probe passes."""
    if image:
        return probe_container_launch(image, command)
    return probe_host_launch(command)


def probe_container_launch(image: str, command: Sequence[str]) -> str | None:
    """Why this image cannot start ``command``, or None when the probe exits 0."""
    argv = launch_probe_argv(image, command)
    try:
        completed = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=LAUNCH_PROBE_TIMEOUT_S)
    except FileNotFoundError:
        return "docker executable not found"
    except subprocess.TimeoutExpired:
        return f"launch probe timed out after {LAUNCH_PROBE_TIMEOUT_S:.0f}s"
    if completed.returncode == 0:
        return None
    detail = (completed.stderr or completed.stdout or "").strip()
    tail = detail.splitlines()[-1] if detail else "no output"
    return f"exit {completed.returncode}: {tail}"


def _docker(*arguments: str) -> None:
    """One docker command whose failure is not this process's problem."""
    try:
        completed = subprocess.run(["docker", *arguments], capture_output=True, text=True, check=False, timeout=60)
    except subprocess.TimeoutExpired:
        logger.warning("docker %s did not return within 60s", " ".join(arguments))
        return
    if completed.returncode != 0:
        logger.debug("docker %s: %s", " ".join(arguments), completed.stderr.strip())
