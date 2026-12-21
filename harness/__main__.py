"""Load configuration and run a live or simulated episode."""

import argparse
import logging
import sys
from dataclasses import replace
from pathlib import Path

from harness.config import load_episode_config
from harness.continuous import run_continuous_episode
from harness.dryrun import dry_run_environment
from harness.envfile import export_env_file
from harness.episode import live_environment, run_episode
from harness.errors import HarnessError
from scoring.errors import ScoringError
from scoring.release import load_release

DEFAULT_RELEASES_DIR = Path("releases")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run one SRE-Marathon episode.")
    parser.add_argument("--config", required=True, help="the episode config to run")
    parser.add_argument("--out", default="runs", help="where the bundle directory is written")
    parser.add_argument("--null", action="store_true", help="run without an agent, for the degradation reference")
    parser.add_argument(
        "--continuous",
        action="store_true",
        help="run the schedule of overlapping problems (config 'problems:') instead of one fault",
    )
    parser.add_argument("--dry-run", action="store_true", help="run against a stub world, with no cluster")
    parser.add_argument("--run-id", help="override the run id, so one schedule can produce several runs")
    parser.add_argument(
        "--release",
        type=Path,
        default=None,
        help=f"the release directory; defaults to {DEFAULT_RELEASES_DIR}/<release id from the episode config>",
    )
    arguments = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    # This process is the only one allowed to hold the provider credential.
    export_env_file()

    try:
        config = load_episode_config(arguments.config)
        # The reference run uses the same episode file, so without a distinct id it would try to record into the agent run's bundle directory.
        run_id = arguments.run_id or (f"{config.run_id}-null" if arguments.null else config.run_id)
        config = replace(config, run_id=run_id)
        release_dir = arguments.release or DEFAULT_RELEASES_DIR / config.release_id
        release = load_release(release_dir, expected_id=config.release_id)
        environment = dry_run_environment(config) if arguments.dry_run else live_environment(config)
        runner = run_continuous_episode if arguments.continuous else run_episode
        bundle = runner(
            config,
            environment,
            Path(arguments.out),
            release=release,
            with_agent=not arguments.null,
            execution_mode="dry_run" if arguments.dry_run else "live",
        )
    except (HarnessError, ScoringError) as exc:
        print(f"harness: {exc}", file=sys.stderr)
        return 1

    print(bundle)
    return 0


if __name__ == "__main__":
    sys.exit(main())
