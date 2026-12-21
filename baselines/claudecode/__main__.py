"""One invocation of Claude Code: `python -m baselines.claudecode --turn N`, as the harness starts it each tick."""

import argparse
import logging
import sys

from baselines.claudecode import runtime
from baselines.common.xtrack import ContractError, Settings

logger = logging.getLogger("marathon.baselines.claudecode")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m baselines.claudecode", description=__doc__)
    parser.add_argument("--turn", type=int, required=True, help="the tick this invocation answers")
    arguments = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s", stream=sys.stderr)

    try:
        settings = Settings.from_environment()
        return runtime.run_turn(settings, arguments.turn)
    except ContractError as exc:
        logger.error("%s", exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
