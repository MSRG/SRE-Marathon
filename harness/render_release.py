"""Render a benchmark release from the oracle library and an episode config, with no measurement.

This is how the current pipeline makes a release. The alternative, ``harness/certify.py``, injects
every problem alone on an idle cluster and records the alerts that fire as that problem's signature.
It costs about 1.5 hours of cluster time per application, and the scorer does not read signatures:
an alert reaches a problem through the ledger's own cone, window and namespace. So a rendered release
needs no measurement beyond its reference.

What a release still has to say is the artifact predicate per problem, the objectives and operational
limits the scorer reads, the request paths that belong to which service, and the reference impact
the degradation metric divides by. The first three are authored — in the oracle library and
in the episode config — and are copied here. Only the reference is measured, and it comes from an
ordinary agentless run of the same schedule:

    python -m harness --config <episode yaml> --continuous --null --out runs/null
    python -m harness.render_release --library <yaml> --config <episode yaml> \\
        --release-dir releases/<id> --routes <json> --refs-from runs/null/<run id>-null

``harness/certify.py`` is not used by the current pipeline and is kept for future use. It imports
the two writers below rather than keeping copies of them.
"""

import argparse
import hashlib
import json
import logging
import sys
from pathlib import Path

from pydantic import ValidationError

from envs.telemetry import deploy as telemetry
from harness.config import EpisodeConfig, load_episode_config
from harness.errors import FrozenReleaseError, HarnessError, UnadmittedProblemError
from harness.library import LibraryProblem, load_library
from harness.tools import FORBIDDEN_OPERATIONS, MUTATING_BUDGET_PER_TICK
from scoring.bundle import load_bundle
from scoring.errors import ScoringError
from scoring.metrics import degradation
from scoring.release import (
    ALIASES_FILE,
    PROBLEMS_DIR,
    REFS_FILE,
    RELEASE_FILE,
    ROUTES_FILE,
    RULES_FILE,
    AliasTable,
    load_release,
)

logger = logging.getLogger("marathon.harness.render_release")

DEFAULT_LIBRARY = "harness/configs/problems/library-as.yaml"
ALIASES_DIR = Path(__file__).resolve().parent / "configs" / "aliases"

SHARED_ALLOWLIST = ("otel-collector",)
"""Services any action may touch regardless of cone: the shared infrastructure every incident runs through."""


def render(
    config: EpisodeConfig,
    library: dict[str, LibraryProblem],
    release_dir: Path,
    *,
    routes: dict[str, str] | None = None,
    null_bundle: Path | None = None,
) -> None:
    """Write a release for ``config``'s schedule."""
    for scheduled in config.problems:
        if scheduled.spec.problem_id not in library:
            raise KeyError(f"problem {scheduled.spec.problem_id} is not in the oracle library")
    unadmitted = sorted({s.spec.problem_id for s in config.problems if not library[s.spec.problem_id].schedulable})
    if unadmitted:
        raise UnadmittedProblemError(f"no sweep has admitted {', '.join(unadmitted)}; sweep them before rendering")

    alias_directory = "as"
    for application, directory in (("online-boutique", "ob"), ("train-ticket", "tt")):
        if config.app == application or config.app.startswith(application + "-"):
            alias_directory = directory
            break
    write_aliases(release_dir, ALIASES_DIR / alias_directory / ALIASES_FILE)
    rule_ids, rules_sha256 = write_rules(release_dir, config.app)
    write_release_json(release_dir, config, rule_ids=rule_ids, rules_sha256=rules_sha256)
    for scheduled in config.problems:
        write_problem(release_dir, library[scheduled.spec.problem_id])
    if routes is not None:
        (release_dir / ROUTES_FILE).write_text(json.dumps(routes, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        logger.info("wrote %d routes", len(routes))
    if null_bundle is not None:
        from scripts.check_reference_bundle import reference_identity_failures

        failures = reference_identity_failures(null_bundle, config)
        if failures:
            raise HarnessError("; ".join(failures))
        uim_null, offered_requests = null_reference(null_bundle, release_dir, config.release_id)
        write_references(release_dir, config.seed, uim_null, offered_requests)


def _read_aliases(path: Path) -> tuple[bytes, AliasTable]:
    """Validate a complete alias document before changing any release files."""
    try:
        content = path.read_bytes()
        payload = json.loads(content)
        if not isinstance(payload, dict) or any(
            not isinstance(payload.get(key), list) for key in ("artifact_aliases", "category_aliases")
        ):
            raise ValueError("expected artifact_aliases and category_aliases arrays")
        table = AliasTable.model_validate(payload)
        for pairs in (table.artifact_aliases, table.category_aliases):
            if any(not left.strip() or not right.strip() for left, right in pairs):
                raise ValueError("alias pairs must contain two nonempty names")
    except (OSError, ValueError, ValidationError) as exc:
        raise HarnessError(f"cannot load aliases from {path}: {exc}") from exc
    return content, table


def write_aliases(release_dir: Path, template_path: Path) -> None:
    """Copy the fixed template, preserving equivalent existing files and refusing conflicts."""
    content, template = _read_aliases(template_path)
    destination = release_dir / ALIASES_FILE
    if destination.exists():
        _, existing = _read_aliases(destination)
        if existing != template:
            raise FrozenReleaseError(
                f"{destination} differs from alias template {template_path}; "
                "existing aliases were not changed. Render a successor release instead."
            )
        logger.info("%s already matches the alias template and was left alone", destination)
        return
    release_dir.mkdir(parents=True, exist_ok=True)
    with destination.open("xb") as handle:
        handle.write(content)
    logger.info("copied aliases from %s", template_path)


def write_release_json(
    release_dir: Path,
    config: EpisodeConfig,
    *,
    rule_ids: tuple[str, ...] = (),
    rules_sha256: str = "",
) -> None:
    """The release header, from the episode config and what the harness enforces."""
    path = release_dir / RELEASE_FILE
    release_dir.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        logger.info("%s already exists and was left alone", path)
        return
    payload = {
        "release_id": config.release_id,
        "rule_pack": config.rule_pack,
        "library": config.library,
        "app": config.app,
        # The recorder exports the scored series on this grid, so it is also the spacing a hole in them is measured against.
        "scrape_interval_s": config.series_step_s,
        "mutating_budget_per_tick": MUTATING_BUDGET_PER_TICK,
        "shared_allowlist": list(SHARED_ALLOWLIST),
        "forbidden_operations": list(FORBIDDEN_OPERATIONS),
        "objectives": [
            {"service": scored.service, "latency_threshold_ms": scored.latency_threshold_ms}
            for scored in config.scored_services
        ],
        "alert_rule_ids": list(rule_ids),
        "alert_rules_sha256": rules_sha256,
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def write_rules(release_dir: Path, app: str) -> tuple[tuple[str, ...], str]:
    """Write ``rules.json`` for the layers this application enables, and return its digest."""
    release_dir.mkdir(parents=True, exist_ok=True)
    rule_ids = telemetry.enabled_rule_ids(app)
    text = json.dumps(list(rule_ids), indent=2) + "\n"
    (release_dir / RULES_FILE).write_text(text, encoding="utf-8")
    logger.info("wrote %d rule ids", len(rule_ids))
    return rule_ids, hashlib.sha256(text.encode("utf-8")).hexdigest()


def write_problem(release_dir: Path, entry: LibraryProblem) -> None:
    """One problem's artifact predicate, which is the only thing a release still says about it."""
    problems = release_dir / PROBLEMS_DIR
    problems.mkdir(parents=True, exist_ok=True)
    payload = {
        "problem_id": entry.spec.problem_id,
        "artifact": entry.artifact.model_dump(exclude_defaults=True),
    }
    (problems / f"{entry.spec.problem_id}.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def write_references(release_dir: Path, seed: int, uim_null: float, offered_requests: float) -> None:
    """Write ``refs.json`` with the measured null, the requests it offered, and the oracle of 0.0.

    ``offered_requests`` comes from that null bundle's degradation integral. A reference that
    lacks it cannot be compared on load. Existing release files are not rewritten by hand.
    """
    path = release_dir / REFS_FILE
    table = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    table[str(seed)] = {"null": uim_null, "oracle": 0.0, "offered_requests": offered_requests}
    path.write_text(json.dumps(table, indent=2) + "\n", encoding="utf-8")
    logger.info(
        "wrote references for seed %d: null=%.3f offered_requests=%.3f oracle=0.0",
        seed,
        uim_null,
        offered_requests,
    )


def null_reference(bundle_path: Path, release_dir: Path, expected_id: str) -> tuple[float, float]:
    """The agentless run's user-impact integral and the requests that integral was weighted by."""
    bundle = load_bundle(bundle_path, verify_seal=True)
    measured = degradation.compute(bundle, load_release(release_dir, expected_id=expected_id))
    return measured.uim, measured.offered_requests


def check_release_is_unwritten(release_dir: Path, *, force: bool) -> None:
    """Refuse to write into a release that already carries per-problem outputs or references."""
    existing = sorted((release_dir / PROBLEMS_DIR).glob("*.json")) if (release_dir / PROBLEMS_DIR).is_dir() else []
    if not existing and not (release_dir / REFS_FILE).is_file():
        return
    if force:
        logger.warning("overwriting the existing contents of %s, as --force asks", release_dir)
        return
    raise FrozenReleaseError(
        f"{release_dir} already carries {len(existing)} problems. A release is frozen once a run has "
        "been scored under it: render a successor release directory instead. Pass --force only for a "
        "release you know nothing has been scored against."
    )


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description="Render a benchmark release. No cluster, no measurement.")
    parser.add_argument("--config", required=True, help="the scored schedule this release is for")
    parser.add_argument("--release-dir", required=True, help="the release directory to write")
    parser.add_argument("--library", default=DEFAULT_LIBRARY, help="the oracle library the artifacts come from")
    parser.add_argument("--routes", help="a JSON object mapping request paths to the services that serve them")
    parser.add_argument("--refs-from", help="an agentless bundle of this schedule, for the degradation reference")
    parser.add_argument(
        "--force",
        action="store_true",
        help="overwrite an existing release; never use it on one a run has been scored under",
    )
    arguments = parser.parse_args(argv)

    try:
        config = load_episode_config(arguments.config)
        release_dir = Path(arguments.release_dir)
        if arguments.refs_from:
            from scripts.check_reference_bundle import reference_identity_failures

            failures = reference_identity_failures(Path(arguments.refs_from), config)
            if failures:
                raise HarnessError("; ".join(failures))
        check_release_is_unwritten(release_dir, force=arguments.force)
        routes = json.loads(Path(arguments.routes).read_text(encoding="utf-8")) if arguments.routes else None
        render(
            config,
            load_library(arguments.library),
            release_dir,
            routes=routes,
            null_bundle=Path(arguments.refs_from) if arguments.refs_from else None,
        )
    except (HarnessError, ScoringError, KeyError, OSError, json.JSONDecodeError) as exc:
        # These refusals are by design — a frozen release, a problem the library does not carry, a null bundle that is not there.
        print(f"render_release: {exc}", file=sys.stderr)
        return 1

    print(release_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
