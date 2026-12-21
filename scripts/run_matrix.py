#!/usr/bin/env python3
"""Expand the evaluation matrix into one episode per cell, and run them.

A cell is one agent, on one backend, at one seed. This writes a derived episode config per cell —
the base episode with its run id, seed, and agent command replaced — and invokes the harness on it
with that backend pinned in the environment. Nothing here computes or reports a number: the
bundles it produces are read by the scorer, which is the only thing that scores.

    uv run python scripts/run_matrix.py --list
    uv run python scripts/run_matrix.py --dry-run --out runs/
    uv run python scripts/run_matrix.py --agent react --provider anthropic --out runs/
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from dataclasses import dataclass, replace
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MATRIX = ROOT / "baselines" / "configs" / "matrix.yaml"


@dataclass(frozen=True)
class Cell:
    """One run: which agent, on which backend, at which seed."""

    agent_id: str
    module: str
    provider: str
    model: str
    seed: int
    image: str | None = None
    """The container image the agent runs in, built by `scripts/agent_images.py`. A cell with no
    image runs the agent as a host subprocess, which is the weaker boundary (`harness/container.py`)."""
    environment: tuple[tuple[str, str], ...] = ()
    args: tuple[str, ...] = ()
    """Arguments appended to the module command, so one module can serve two rows (keep-rules is
    keep-agent with `--rules-only`). The harness appends `--turn` after them."""
    model_override: bool = False

    @property
    def run_id(self) -> str:
        """A run id that says what the run was, because a bundle is read long after it was made.

        The model is part of the id. Two backbones on one provider would otherwise share a bundle path.
        """
        return f"{self.agent_id}-{self.provider}-{_model_slug(self.model)}-seed{self.seed}"


def _model_slug(model: str) -> str:
    """A path-safe piece of a run id. Dots and slashes become dashes; nothing else is kept."""
    slug = re.sub(r"[^A-Za-z0-9]+", "-", model).strip("-").lower()
    return slug or "model"


def require_unique_run_ids(selected: list[Cell]) -> None:
    """Refuse a matrix whose cells would overwrite one another's bundles."""
    seen: dict[str, str] = {}
    for cell in selected:
        previous = seen.get(cell.run_id)
        if previous is not None:
            raise SystemExit(
                f"run_matrix: run id {cell.run_id} is shared by {previous} and {cell.provider}:{cell.model}"
            )
        seen[cell.run_id] = f"{cell.provider}:{cell.model}"


def cells(matrix: dict) -> list[Cell]:
    return [
        Cell(
            agent_id=agent["id"],
            module=agent["module"],
            provider=model["provider"],
            model=model["model"],
            seed=int(seed),
            image=agent.get("image"),
            environment=tuple(sorted((str(name), str(value)) for name, value in agent.get("environment", {}).items())),
            args=tuple(str(argument) for argument in agent.get("args", [])),
        )
        for agent in matrix["agents"]
        for model in matrix["models"]
        for seed in matrix["seeds"]
    ]


def episode_for(cell: Cell, base: dict, directory: Path) -> Path:
    """The base episode with this cell's identity in it, written where the harness can read it."""
    derived = dict(base)
    derived["run_id"] = cell.run_id
    derived["seed"] = cell.seed
    derived["agent_id"] = cell.agent_id
    # Inside the image the interpreter is already the environment, so the launcher the host path
    # needs would be one process too many and a `uv` that is not installed there.
    command = ["python", "-m", cell.module] if cell.image else ["uv", "run", "python", "-m", cell.module]
    command += list(cell.args)
    derived["agent"] = {**base["agent"], "command": command}
    if cell.image:
        derived["agent"]["image"] = cell.image
    if cell.environment:
        derived["agent"]["environment"] = dict(cell.environment)
    path = directory / f"{cell.run_id}.yaml"
    path.write_text(yaml.safe_dump(derived, sort_keys=False))
    return path


def refuse_relabelled_seeds(base: dict, selected: list[Cell]) -> None:
    """A schedule already fixes its seed, so the matrix may not vary the seed over it.

    `episode_for` writes the cell's seed into the derived config but copies `problems:` across
    untouched, and a schedule is a pure function of the seed it was generated at
    (`harness/schedule.py`). So a matrix that names several seeds over a base that carries a
    schedule runs *one* schedule several times and files each under a different seed. Nothing
    downstream can see it: the ledger, the bundle and the metrics all read the seed the config
    states. The degradation metric then normalizes against `refs.json[seed]`, which is the null of a
    schedule that never ran, and the aggregation stage averages what it believes are independent
    seeds of one condition.

    Varying the seed is only meaningful for an episode whose faults the harness draws at run time.
    For a schedule, a second seed is a second config, generated by `python -m harness.schedule`.
    """
    if not base.get("problems"):
        return
    stated = base.get("seed")
    wrong = sorted({cell.seed for cell in selected if cell.seed != stated})
    if wrong:
        raise SystemExit(
            f"run_matrix: the episode carries a {len(base['problems'])}-problem schedule generated at "
            f"seed {stated}, so it cannot be run at seed(s) {wrong}. A schedule's seed is fixed when it "
            "is generated: render one config per seed with `python -m harness.schedule --seed <n>` and "
            "give each its own matrix, or filter this one with `--seed "
            f"{stated}`."
        )


def run(cell: Cell, config: Path, out: Path, *, dry_run: bool, continuous: bool) -> int:
    """One cell. The backend is pinned in the environment, which is where the proxy reads it."""
    command = ["uv", "run", "python", "-m", "harness", "--config", str(config), "--out", str(out)]
    if continuous:
        # The harness runs a `problems:` schedule as one episode only when told to. Without the
        # flag it injects the schedule's first problem alone and scores a storm as a single fault.
        command.append("--continuous")
    if dry_run:
        command.append("--dry-run")
    environment = {**os.environ, "MARATHON_PROVIDER": cell.provider, "MARATHON_MODEL_ID": cell.model}
    print(f"--- {cell.run_id}: {cell.module} on {cell.provider}:{cell.model}", flush=True)
    return subprocess.run(command, env=environment, cwd=ROOT, check=False).returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--matrix", type=Path, default=DEFAULT_MATRIX)
    parser.add_argument("--episode", type=Path, help="use this base episode and its seed when it contains a schedule")
    parser.add_argument("--out", type=Path, default=ROOT / "runs")
    parser.add_argument("--agent", action="append", help="only these agent ids (repeatable)")
    parser.add_argument("--provider", action="append", help="only these providers (repeatable)")
    parser.add_argument("--model", help="override the model for one explicitly selected provider")
    parser.add_argument("--seed", action="append", type=int, help="only these seeds (repeatable)")
    parser.add_argument("--dry-run", action="store_true", help="run every cell against the stub world")
    parser.add_argument("--list", action="store_true", help="print the cells and stop")
    arguments = parser.parse_args(argv)
    if arguments.model and (
        len(arguments.provider or []) != 1 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", arguments.model)
    ):
        parser.error(
            "--model requires one --provider and a model ID containing letters, digits, dots, underscores or hyphens"
        )

    matrix = yaml.safe_load(arguments.matrix.read_text())
    episode = arguments.episode or ROOT / matrix["episode"]
    base = yaml.safe_load(episode.read_text())
    if arguments.episode and base.get("problems"):
        matrix = {**matrix, "seeds": [base["seed"]]}
    selected = [
        cell
        for cell in cells(matrix)
        if (not arguments.agent or cell.agent_id in arguments.agent)
        and (not arguments.provider or cell.provider in arguments.provider)
        and (not arguments.seed or cell.seed in arguments.seed)
    ]
    if not selected:
        parser.error("no cell matched those filters")
    if arguments.model:
        selected = list(dict.fromkeys(replace(cell, model=arguments.model, model_override=True) for cell in selected))
    require_unique_run_ids(selected)

    # Before the listing, not after: a matrix this guard refuses cannot be run at all, and `--list`
    # printing its cells as though it could is how two shipped matrices read as ready for four seeds
    # they can never be run at.
    refuse_relabelled_seeds(base, selected)

    if arguments.list:
        for cell in selected:
            print(f"{cell.run_id}\t{cell.module}\t{cell.provider}:{cell.model}")
        print(f"{len(selected)} cell(s)")
        return 0

    arguments.out.mkdir(parents=True, exist_ok=True)
    configs = arguments.out / "matrix-configs"
    configs.mkdir(exist_ok=True)

    # Continuous-ness is a property of the episode, not of the matrix: every cell derives from this
    # one base, so a base that carries a schedule makes every cell a continuous run.
    continuous = bool(base.get("problems"))

    failed = []
    for cell in selected:
        config = episode_for(cell, base, configs)
        if run(cell, config, arguments.out, dry_run=arguments.dry_run, continuous=continuous):
            # A cell that failed is reported and the matrix goes on. A run that never started is
            # not a result either way, and stopping would cost the cells after it.
            failed.append(cell.run_id)

    print(f"\n{len(selected) - len(failed)} of {len(selected)} cell(s) produced a bundle")
    if failed:
        print("failed: " + ", ".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
