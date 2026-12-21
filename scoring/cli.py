"""The ``marathon-score`` entry point.

    uv run python -m scoring <bundle> --out metrics.json [--release <dir>]

All file access lives here; everything inward is pure. The metrics document is written as UTF-8
whatever the host's locale says, so that two hosts scoring one bundle write the same bytes.
"""

import argparse
import logging
import os
import sys
from pathlib import Path

from scoring.bundle import load_bundle
from scoring.errors import ScoringError
from scoring.output import to_json
from scoring.release import load_release
from scoring.scorer import score

logger = logging.getLogger("marathon.scoring.cli")

DEFAULT_RELEASES_DIR = Path("releases")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="marathon-score", description="Score a run bundle offline.")
    parser.add_argument("bundle", type=Path, help="the sealed run bundle directory")
    parser.add_argument("--out", type=Path, default=Path("metrics.json"), help="where to write the metrics document")
    parser.add_argument(
        "--release",
        type=Path,
        default=None,
        help=f"the release directory; defaults to {DEFAULT_RELEASES_DIR}/<release id from the manifest>",
    )
    parser.add_argument(
        "--no-verify-seal",
        action="store_true",
        help="skip seal verification; for bundles being authored, never for a scored run",
    )
    parser.add_argument("--verbose", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        bundle = load_bundle(args.bundle, verify_seal=not args.no_verify_seal)
        release_id = bundle.manifest.versions.benchmark_release
        release_dir = args.release or DEFAULT_RELEASES_DIR / release_id
        release = load_release(release_dir, expected_id=release_id)
        document = score(bundle, release)
    except ScoringError as exc:
        print(f"marathon-score: {exc}", file=sys.stderr)
        return 1

    _write_atomic(args.out, to_json(document))
    print(f"scored {bundle.manifest.run_id} ({len(bundle.ledger)} problems) -> {args.out}")
    return 0


def _write_atomic(path: Path, text: str) -> None:
    """Replace ``path`` only after the new bytes are durable.

    A killed writer leaves the previous file, or no file. It does not leave a non-empty partial
    document that the next attempt treats as a finished score.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


if __name__ == "__main__":
    sys.exit(main())
