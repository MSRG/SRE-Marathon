"""CLI for the patch-campaign spike.

python -m faults.patch_campaign run                       # every patch, 60s interval
python -m faults.patch_campaign run --interval 300        # hold 5 minutes after Ready
python -m faults.patch_campaign run --only UPD-06,UPD-09
python -m faults.patch_campaign run --dry-run             # which patches apply, build nothing
python -m faults.patch_campaign revert                    # everything back to baseline
"""

import argparse
from pathlib import Path

from .campaign import (
    DEFAULT_NAMESPACE,
    IMAGE_REPOSITORY,
    CampaignConfig,
    baseline_source_commit,
    baseline_tag,
    default_fork,
    drifted_services,
    revert,
    run,
    wait_service_on_image,
)
from .catalog import load, load_all
from .errors import CampaignError

DEFAULT_FORK = default_fork()


def select(args: argparse.Namespace) -> tuple:
    if args.only:
        return tuple(load(patch_id.strip()) for patch_id in args.only.split(","))
    patches = load_all()
    if args.skip:
        skipped = {patch_id.strip() for patch_id in args.skip.split(",")}
        patches = tuple(patch for patch in patches if patch.id not in skipped)
    return patches


def cmd_run(args: argparse.Namespace) -> int:
    patches = select(args)
    config = CampaignConfig(
        fork=args.fork,
        source_ref=args.source_ref,
        interval_seconds=args.interval,
        ready_timeout_seconds=args.ready_timeout,
        namespace=args.namespace,
        no_cache=args.no_cache,
        accumulate=args.accumulate,
        dry_run=args.dry_run,
        build_only=args.build_only,
    )
    results = run(patches, config)

    print(f"\n{'patch':10} {'status':9} services")
    for result in results:
        print(f"{result.patch_id:10} {result.status:9} {', '.join(result.services)}")
    counts: dict[str, int] = {}
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1
    print("\n" + "  ".join(f"{status}={count}" for status, count in sorted(counts.items())))
    expected = "applies" if config.dry_run else "built" if config.build_only else "applied"
    return 0 if results and all(result.status == expected for result in results) else 1


def cmd_revert(args: argparse.Namespace) -> int:
    tag = baseline_tag()
    drifted = drifted_services(args.namespace, tag)
    if not drifted:
        print(f"nothing to revert — every service in {args.namespace} is on the baseline image")
        return 0
    for service in drifted:
        revert(service, tag, args.namespace)
        wait_service_on_image(
            service,
            f"{IMAGE_REPOSITORY}:{tag}-{service}",
            args.namespace,
            args.ready_timeout,
        )
        print(f"reverted {service}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="faults.patch_campaign", description=__doc__)
    parser.add_argument("--fork", type=Path, default=DEFAULT_FORK)
    parser.add_argument("--namespace", default=DEFAULT_NAMESPACE, help="site stack to inject into")
    parser.add_argument("--ready-timeout", type=float, default=600.0, help="seconds to wait for pods Ready")
    sub = parser.add_subparsers(dest="command", required=True)

    run_parser = sub.add_parser("run", help="apply patches one at a time")
    run_parser.add_argument(
        "--source-ref",
        default=baseline_source_commit(),
        help="fork ref the patches are applied to (default: image-pin source_commit)",
    )
    run_parser.add_argument(
        "--interval", type=float, default=60.0, help="seconds to hold after all pods are Ready (default 60)"
    )
    run_parser.add_argument("--only", help="comma-separated patch ids to run")
    run_parser.add_argument("--skip", help="comma-separated patch ids to exclude")
    run_parser.add_argument("--accumulate", action="store_true", help="leave each patch in place instead of reverting")
    run_parser.add_argument("--no-cache", action="store_true", help="force --no-cache builds (the strict path)")
    run_parser.add_argument("--build-only", action="store_true", help="build and load images; do not inject")
    run_parser.add_argument("--dry-run", action="store_true", help="report which patches apply; build nothing")
    run_parser.set_defaults(func=cmd_run)

    revert_parser = sub.add_parser("revert", help="return every drifted service to the baseline image")
    revert_parser.set_defaults(func=cmd_revert)

    args = parser.parse_args()
    try:
        return args.func(args)
    except CampaignError as error:
        raise SystemExit(f"patch-campaign: {error}") from error


if __name__ == "__main__":
    raise SystemExit(main())
