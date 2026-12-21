"""How ``run-storm.sh --agent`` fills the episode's agent command.

Inside a container image the interpreter is already installed, so the command is
``python -m``. ``uv run`` is only for a host process. ``sample_run.sh --agent`` is
that host path: it deletes ``agent.image`` and keeps ``uv run``.
"""

from typing import Any

INREPO_IMAGE = "marathon-agent-inrepo:dev"
ORBIT_IMAGE = "marathon-agent-orbit:dev"
KNOWN_IMAGES = frozenset({INREPO_IMAGE, ORBIT_IMAGE})
MODULES = {"runbook": "runbook", "react": "react", "rag": "rag", "orbit": "orbit"}


def container_command(module: str) -> list[str]:
    """Argv that runs inside an image which already has Python on ``PATH``."""
    return ["python", "-m", module]


def host_command(module: str) -> list[str]:
    """Argv for a checkout on the host, where the project environment is ``uv``."""
    return ["uv", "run", "python", "-m", module]


def apply_cli_agent(config: dict[str, Any], agent_id: str) -> None:
    """Point ``config`` at one in-repo baseline, preserving a container image when one is set."""
    module = "baselines." + MODULES[agent_id]
    config["agent_id"] = agent_id
    suffix = "-" + agent_id
    run_id = str(config.get("run_id", ""))
    if not run_id.endswith(suffix):
        config["run_id"] = run_id + suffix
    agent = config.setdefault("agent", {})
    if not isinstance(agent, dict):
        raise TypeError("agent must be a mapping")
    if agent.get("image") in KNOWN_IMAGES:
        agent["image"] = ORBIT_IMAGE if agent_id == "orbit" else INREPO_IMAGE
    if agent.get("image"):
        agent["command"] = container_command(module)
    else:
        agent["command"] = host_command(module)
