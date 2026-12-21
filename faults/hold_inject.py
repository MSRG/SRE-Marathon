"""Hold-inject a site-local fault, then auto-recover after DEFAULT_AUTO_RECOVER_S.

Example (paymentFailure on z-a for 30 minutes):

  uv run python -m faults.hold_inject --site z-a --flag paymentFailure
  uv run python -m faults.hold_inject --site z-a --flag paymentFailure --recover-after-s 60
"""

from __future__ import annotations

import argparse
import json
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from sregym.generators.fault.inject_otel import OtelFaultInjector

from faults.policy import DEFAULT_AUTO_RECOVER_S

SITES = {
    "z-a": "astronomy-shop-a",
    "z-b": "astronomy-shop-b",
}
JOURNAL = Path("runs/hold_inject/injections.jsonl")


def _utc() -> str:
    return datetime.now(UTC).isoformat()


def _journal(event: dict[str, object]) -> None:
    JOURNAL.parent.mkdir(parents=True, exist_ok=True)
    with JOURNAL.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, sort_keys=True) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", choices=sorted(SITES), default="z-a")
    parser.add_argument("--flag", default="paymentFailure")
    parser.add_argument(
        "--recover-after-s",
        type=int,
        default=DEFAULT_AUTO_RECOVER_S,
        help=f"auto-recover after N wall seconds (default {DEFAULT_AUTO_RECOVER_S})",
    )
    parser.add_argument(
        "--no-wait",
        action="store_true",
        help="return after scheduling recover in a daemon thread (process must stay alive)",
    )
    args = parser.parse_args()
    namespace = SITES[args.site]
    injector = OtelFaultInjector(namespace)
    started = time.monotonic()
    applied_utc = _utc()
    injector.inject_fault(args.flag)
    record = {
        "kind": "hold_inject",
        "problem_id": f"otel.{args.flag}",
        "binding": args.site,
        "namespace": namespace,
        "flag": args.flag,
        "scheduled_recover_after_s": args.recover_after_s,
        "applied_at_utc": applied_utc,
        "status": "active",
    }
    _journal({"event": "apply", **record})
    print(f"injected {args.flag} on {args.site} ({namespace}); auto-recover in {args.recover_after_s}s")

    def recover() -> None:
        recovered_utc = _utc()
        injector.recover_fault(args.flag)
        _journal(
            {
                "event": "recover",
                **record,
                "recovered_at_utc": recovered_utc,
                "active_wall_s": round(time.monotonic() - started, 3),
                "status": "recovered",
            }
        )
        print(f"recovered {args.flag} on {args.site} at {recovered_utc}")

    # Non-daemon in both modes: a daemon timer is killed by interpreter shutdown, so `--no-wait`
    # under the `python -m` entrypoint (`raise SystemExit(main())`) would exit before recover ran
    # and leave the fault injected. Non-daemon holds the process open until recover fires, which is
    # what "keep this process alive" already promised.
    timer = threading.Timer(args.recover_after_s, recover)
    timer.daemon = False
    timer.start()
    if args.no_wait:
        print("recover scheduled in background; keep this process alive")
        return 0
    timer.join()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
