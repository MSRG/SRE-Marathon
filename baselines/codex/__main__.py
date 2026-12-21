"""One invocation of Codex: `python -m baselines.codex --turn N`, as the harness starts it each tick."""

import argparse
import logging
import sys

from baselines.codex import runtime
from baselines.common.xtrack import ContractError, Settings

logger = logging.getLogger("marathon.baselines.codex")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m baselines.codex", description=__doc__)
    parser.add_argument("--turn", type=int, required=True, help="the tick this invocation answers")
    arguments = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s", stream=sys.stderr)
    try:
        return runtime.run_turn(Settings.from_environment(), arguments.turn)
    except ContractError as exc:
        logger.error("%s", exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
