"""The ``marathon-aggregate`` entry point.

    uv run python -m analysis <metrics.json...> [--index index.yaml] --out results/

All file access lives here; everything inward is pure. A run directory may be given instead of a
document, because a bundle directory is what a campaign has on disk.
"""

import argparse
import logging
import sys
from pathlib import Path

from analysis.aggregate import aggregate
from analysis.emit import write_excluded, write_results
from analysis.errors import AnalysisError, NothingToAggregate
from analysis.inputs import load_index, load_inputs

logger = logging.getLogger("marathon.analysis.cli")

METRICS_FILE = "metrics.json"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="marathon-aggregate",
        description="Aggregate scored runs into the published tables.",
    )
    parser.add_argument("metrics", type=Path, nargs="+", help="metrics documents, or run directories holding one")
    parser.add_argument(
        "--index",
        type=Path,
        default=None,
        help="run index: per-run condition, exclusions with their reason, and ablation controls",
    )
    parser.add_argument("--out", type=Path, required=True, help="directory for results.json and the CSV tables")
    parser.add_argument("--verbose", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        index = load_index(args.index) if args.index else None
        inputs = load_inputs([_resolve(path) for path in args.metrics], index)
        written = write_results(aggregate(inputs), args.out)
    except NothingToAggregate as exc:
        # "Excluded *and* reported" holds even when nothing survives: a campaign that lost every
        # seed gets each run named with its reason, in the same table a partial loss would print.
        print(f"marathon-aggregate: {exc}", file=sys.stderr)
        for run in exc.excluded:
            print(f"  {run.run_id}: {run.reason}", file=sys.stderr)
        write_excluded(exc.excluded, args.out)
        return 1
    except AnalysisError as exc:
        print(f"marathon-aggregate: {exc}", file=sys.stderr)
        return 1

    print(
        f"aggregated {len(inputs.runs)} runs ({len(inputs.excluded)} excluded) "
        f"under release {inputs.versions['benchmark_release']} -> {written[0]}"
    )
    return 0


def _resolve(path: Path) -> Path:
    return path / METRICS_FILE if path.is_dir() else path


if __name__ == "__main__":
    sys.exit(main())
