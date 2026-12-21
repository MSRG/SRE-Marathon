"""One command for the whole live end-to-end: cluster up, Director injection, a scored agent run,
and scoring, with a hard dollar cap.

    uv run python scripts/run_e2e.py --max-usd 20
    uv run python scripts/run_e2e.py --dry-run                   # print the plan, touch nothing
    uv run python scripts/run_e2e.py --alert-layers none         # opt out of both rule layers

Modes:
  continuous     the default, and the only mode with a default config: deploy the coverage pack,
                 then run and score the overlapping-fault episode against the config's release.
                 --certify first measures the schedule's alert signatures and null reference
                 with harness.certify, which the current pipeline does not use.
  director-demo  bring the cluster up with the alert-coverage overlay, inject the seed7 schedule
                 continuously, and leave its firing alerts and journal to inspect.
  scored         bring the cluster up on the base pack, run the agent episode, score it.
                 Needs --config naming a single-problem episode.
  all            director-demo, then swap to the base pack and run the scored pipeline. The two run
                 sequentially, never at once: a second live fault stream would corrupt the scored
                 bundle's ledger and its correlation alert denominator.

Every step is one of the existing entrypoints (scripts/env/*, python -m harness|scoring,
python -m faults.director); this script only sequences them and passes parameters. The agent's
per-run spend is hard-capped by the metering proxy through the episode's dollar_budget; --max-usd is
a plan-level guard that refuses to start a run whose budget could exceed it.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]

DEFAULT_CONFIG = "harness/configs/eval/storm-astro-seed8.yaml"
"""The shipped Astronomy Shop storm. Render its release, ``astro-storm-r2``, before a live run."""
DEFAULT_SCHEDULE = "faults/sample_run/seed7.yaml"
# The budget the proxy enforces when neither the CLI nor the config names one, matching the harness
# AgentConfig default (harness/config.py) so the plan guard checks the same ceiling the run uses.
CONFIG_DEFAULT_DOLLAR_BUDGET = 20.0
# The rule layers of envs/telemetry/deploy.py and the environment switch that turns each on. The
# telemetry step turns both on unless told otherwise; a layer's deploy still fails
# preflight when its metric sources are absent.
ALERT_LAYERS = {"infrastructure": "MARATHON_ALERT_INFRASTRUCTURE", "application": "MARATHON_ALERT_APPLICATION"}


@dataclass(frozen=True)
class Step:
    """One sequenced command: a label, an argv, and the environment overrides it runs with."""

    label: str
    argv: tuple[str, ...]
    env: dict[str, str] = field(default_factory=dict)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run_e2e", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--mode", choices=("director-demo", "scored", "all", "continuous"), default="continuous")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--schedule", default=DEFAULT_SCHEDULE, help="the Director schedule to inject")
    parser.add_argument(
        "--compression", type=float, default=None, help="override the schedule's shift-per-wall compression"
    )
    parser.add_argument("--config", default=DEFAULT_CONFIG, help="the scored episode config")
    parser.add_argument("--provider", default=None, help="the agent's model backend; unset leaves the route to .env")
    parser.add_argument("--model", default=None, help="the agent's model; unset leaves the route to .env")
    parser.add_argument("--ticks", type=int, default=None, help="agent rounds; overrides the config")
    parser.add_argument(
        "--dollar-budget",
        type=float,
        default=None,
        help="per-run agent budget, enforced by the proxy; overrides the config when set",
    )
    parser.add_argument(
        "--max-usd", type=float, default=20.0, help="hard plan-level ceiling; refuses to start above it"
    )
    parser.add_argument("--release", default=None, help="release dir; defaults to the config's release id")
    parser.add_argument("--out", default="runs", help="where bundles are written")
    parser.add_argument("--skip-up", action="store_true", help="assume the cluster is already up")
    parser.add_argument("--skip-down", action="store_true", help="leave the cluster running at the end")
    parser.add_argument("--skip-director", action="store_true", help="skip the Director demo in 'all' mode")
    parser.add_argument(
        "--certify",
        action="store_true",
        help="measure the schedule's signatures and null reference first (continuous mode; not used by the pipeline)",
    )
    parser.add_argument("--cert-ticks", type=int, default=3, help="ticks to hold each solo fault when certifying")
    parser.add_argument(
        "--library", default="harness/configs/problems/library-as.yaml", help="the oracle library (continuous mode)"
    )
    parser.add_argument(
        "--alert-layers",
        action="append",
        choices=sorted(ALERT_LAYERS) + ["all", "none"],
        default=None,
        help="the rule layers the telemetry step turns on (continuous mode); repeatable. Default "
        "'all', both infrastructure and application layers; 'none' turns both off. "
        "A second agent on the same release must pass the same layers, or it "
        "observes a different pack",
    )
    parser.add_argument("--dry-run", action="store_true", help="print the plan and exit without running anything")
    return parser


def alert_layer_env(layers: list[str] | None) -> dict[str, str]:
    """The MARATHON_ALERT_* switches envs/telemetry/deploy.py reads for the layers named on the CLI.

    Omitting the option enables both layers. Explicit selections replace that default.
    Every switch is set, on or off, because the step inherits the caller's environment: a layer left
    out must not come back on from a switch exported in the shell. The layers still require their
    metric sources and a compatible application image; telemetry deployment validates those
    prerequisites before applying the rules.
    """
    if layers is None:
        layers = ["all"]
    chosen = set(ALERT_LAYERS) if "all" in layers else set(layers) - {"none"}
    return {switch: "1" if layer in chosen else "0" for layer, switch in sorted(ALERT_LAYERS.items())}


def check_runnable(config_path: str, mode: str) -> None:
    """Refuse a config that cannot honestly be run in this mode. Raises ``ValueError``.

    Two ways a config is wrong before anything starts. It is *retired*: pinned to a release whose
    certification has drifted away from the build, so a run would score against signatures nothing
    fires any more, and report zeros as if they were the agent's. Or it is a multi-fault schedule
    handed to a single-problem mode, where only the first fault would ever be injected.
    """
    config = yaml.safe_load(Path(config_path).read_text(encoding="utf-8"))
    if config.get("retired"):
        raise ValueError(
            f"{config_path} is retired: it is pinned to release {config.get('release_id')!r}, whose "
            "certification has drifted from the current build. Name a config pinned to the current "
            "release with --config."
        )
    if mode in ("scored", "all") and len(config.get("problems") or ()) > 1:
        raise ValueError(
            f"{config_path} is a {len(config['problems'])}-fault schedule and --mode {mode} injects "
            "one problem; run it with --mode continuous."
        )


def _effective_dollar_budget(args: argparse.Namespace) -> float:
    """The budget the proxy will actually enforce: the CLI override if given, else the config's own.

    Falls back to the harness default when neither names one, so the plan guard checks the same
    ceiling the run runs under rather than a hardcoded CLI default that would silently truncate a
    config's declared budget.
    """
    if args.dollar_budget is not None:
        return args.dollar_budget
    config = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    return float(config.get("agent", {}).get("dollar_budget", CONFIG_DEFAULT_DOLLAR_BUDGET))


def estimate_cost(args: argparse.Namespace) -> float:
    """A ceiling on spend: the agent's proxy-enforced budget.

    The agent run cannot exceed its dollar_budget (the proxy stops it), and only the scored modes
    make model calls, so the demo-only mode is free.
    """
    if args.mode == "director-demo":
        return 0.0
    return _effective_dollar_budget(args)


def _agent_route(args: argparse.Namespace) -> dict[str, str]:
    """The provider and model overrides the agent's runs carry, and only those actually given.

    A route left unnamed is left to the harness, which fills ``MARATHON_PROVIDER`` and
    ``MARATHON_MODEL_ID`` from ``.env`` for whatever the environment has not already set. Sending a
    default here instead would set them, so the file could never be obeyed and the pinned route
    could only be changed in this source.
    """
    named = {"MARATHON_PROVIDER": args.provider, "MARATHON_MODEL_ID": args.model}
    return {name: value for name, value in named.items() if value}


def _bundle_paths(config_path: str, out: str) -> tuple[str, str, str]:
    """The run id drives every downstream path: the agent bundle, the null reference, and outputs."""
    run_id = yaml.safe_load(Path(config_path).read_text(encoding="utf-8"))["run_id"]
    agent_bundle = f"{out.rstrip('/')}/{run_id}"
    null_bundle = f"{agent_bundle}-null"
    metrics = f"{agent_bundle}.metrics.json"
    return agent_bundle, null_bundle, metrics


def _release_dir(config_path: str, release_arg: str | None) -> str:
    if release_arg:
        return release_arg
    release_id = yaml.safe_load(Path(config_path).read_text(encoding="utf-8"))["release_id"]
    return f"releases/{release_id}"


def build_plan(args: argparse.Namespace, config_path: str) -> list[Step]:
    """Compose the ordered steps for the chosen mode. Pure: no cluster, no files, no spend."""
    py = sys.executable
    steps: list[Step] = []
    wants_director = args.mode in ("director-demo", "all") and not args.skip_director
    wants_scored = args.mode in ("scored", "all")
    wants_continuous = args.mode == "continuous"

    if not args.skip_up:
        steps.append(Step("preflight", (py, "scripts/env/check.py")))
        steps.append(Step("cluster up", ("bash", "scripts/env/up.sh")))
        steps.append(Step("port-forward start", ("bash", "scripts/env/port-forward.sh", "start")))

    if wants_director:
        # No telemetry step here any more: the rules that used to be layered on for the demo are in
        # the pack itself, so the Director and the scored run see the same one.
        director = (py, "-m", "faults.director", "--schedule", args.schedule)
        compression = ("--compression", str(args.compression)) if args.compression is not None else ()
        steps.append(Step("director (validate schedule)", (*director, "--dry-run", *compression)))
        journal = f"{args.out.rstrip('/')}/director/{Path(args.schedule).stem}.jsonl"
        steps.append(Step("director (inject, live)", (*director, "--journal", journal, *compression)))

    if wants_scored:
        agent_bundle, null_bundle, metrics = _bundle_paths(config_path, args.out)
        release = ("--release", args.release) if args.release else ()
        harness = (py, "-m", "harness", "--config", config_path, "--out", args.out)
        agent_env = _agent_route(args)
        steps.append(Step("null reference run", (*harness, "--null"), agent_env))
        steps.append(Step("scored agent run", harness, agent_env))
        steps.append(Step("score", (py, "-m", "scoring", agent_bundle, "--out", metrics, *release)))

    if wants_continuous:
        # The continuous protocol: run the overlapping-fault episode and score it against the
        # config's release. With --certify, harness.certify first measures the schedule's alert
        # signatures and null reference on the live build; the current pipeline renders its releases
        # with harness.render_release instead, so certification is off unless asked for.
        #
        # Telemetry is redeployed first: deploy.py renders the pack plus every application's pack,
        # and both certification and the scored run need the release's rules live, or the harness
        # refuses at preflight.
        steps.append(Step("telemetry", (py, "envs/telemetry/deploy.py"), alert_layer_env(args.alert_layers)))
        agent_bundle, _null, metrics = _bundle_paths(config_path, args.out)
        release_dir = _release_dir(config_path, args.release)
        release = ("--release", release_dir)
        agent_env = _agent_route(args)
        if args.certify:
            steps.append(
                Step(
                    "certify (signatures + null reference)",
                    (
                        py,
                        "-m",
                        "harness.certify",
                        "--config",
                        config_path,
                        "--release-dir",
                        release_dir,
                        "--library",
                        args.library,
                        "--out",
                        f"{args.out.rstrip('/')}/cert",
                        "--cert-ticks",
                        str(args.cert_ticks),
                    ),
                )
            )
        steps.append(
            Step(
                "scored continuous run",
                (py, "-m", "harness", "--continuous", "--config", config_path, "--out", args.out),
                agent_env,
            )
        )
        steps.append(Step("score", (py, "-m", "scoring", agent_bundle, "--out", metrics, *release)))

    if not args.skip_down and not args.skip_up:
        steps.append(Step("port-forward stop", ("bash", "scripts/env/port-forward.sh", "stop")))
        steps.append(Step("cluster down", ("bash", "scripts/env/down.sh", "--yes")))

    return steps


def _derive_config(args: argparse.Namespace) -> str:
    """Write a temp episode config with ticks and dollar_budget overridden, or return the base path.

    Overriding here is what makes agent rounds and budget CLI parameters: the harness reads them from
    the config, and _agent_environment derives MARATHON_DOLLAR_BUDGET from agent.dollar_budget.
    """
    if args.ticks is None and args.dollar_budget is None:
        return args.config
    config = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    if args.ticks is not None:
        config["ticks"] = args.ticks
    if args.dollar_budget is not None:
        config.setdefault("agent", {})["dollar_budget"] = args.dollar_budget
    handle, path = tempfile.mkstemp(prefix="episode-e2e-", suffix=".yaml", dir=str(ROOT))
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        yaml.safe_dump(config, out, sort_keys=False)
    return path


def _print_plan(args: argparse.Namespace, steps: list[Step], estimate: float) -> None:
    print(f"run_e2e plan — mode={args.mode}, estimated ceiling ${estimate:.2f} of ${args.max_usd:.2f}")
    for index, step in enumerate(steps, 1):
        env = " ".join(f"{k}={v!r}" for k, v in step.env.items() if v)
        suffix = f"   [{env}]" if env else ""
        print(f"  {index:2}. {step.label}: {' '.join(step.argv)}{suffix}")


def _run(steps: list[Step]) -> int:
    for index, step in enumerate(steps, 1):
        env = {**os.environ, **step.env}
        print(f"\n==> [{index}/{len(steps)}] {step.label}: {' '.join(step.argv)}", flush=True)
        result = subprocess.run(step.argv, cwd=str(ROOT), env=env)
        if result.returncode != 0:
            print(f"run_e2e: step {step.label!r} failed with exit {result.returncode}", file=sys.stderr)
            return result.returncode
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)

    try:
        check_runnable(args.config, args.mode)
    except ValueError as exc:
        print(f"run_e2e: {exc}", file=sys.stderr)
        return 2

    estimate = estimate_cost(args)
    if estimate > args.max_usd:
        print(
            f"run_e2e: the plan could spend ${estimate:.2f}, over the ${args.max_usd:.2f} cap; "
            f"lower --dollar-budget or raise --max-usd",
            file=sys.stderr,
        )
        return 2

    if args.dry_run:
        _print_plan(args, build_plan(args, args.config), estimate)
        return 0

    config_path = _derive_config(args)
    steps = build_plan(args, config_path)
    _print_plan(args, steps, estimate)
    try:
        return _run(steps)
    finally:
        if config_path != args.config:
            Path(config_path).unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())
