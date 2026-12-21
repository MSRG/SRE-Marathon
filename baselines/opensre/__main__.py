"""One invocation of OpenSRE: `python -m baselines.opensre --turn N`, as the harness starts it each tick."""

import argparse
import logging
import sys

from baselines.common.xtrack import ContractError, Settings

logger = logging.getLogger("marathon.baselines.opensre")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m baselines.opensre", description=__doc__)
    parser.add_argument("--turn", type=int, required=True, help="the tick this invocation answers")
    arguments = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s", stream=sys.stderr)

    try:
        settings = Settings.from_environment()
    except ContractError as exc:
        logger.error("%s", exc)
        return 2

    # OpenSRE is imported here and nowhere else: a clone without the drop still imports, lints, and tests everything above this line.
    from baselines.opensre import runtime

    return runtime.run_turn(settings, arguments.turn)


if __name__ == "__main__":
    sys.exit(main())
