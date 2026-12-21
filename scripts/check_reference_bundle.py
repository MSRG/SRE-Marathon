#!/usr/bin/env python3
"""Is this agentless bundle fit to be the reference a whole release is normalized against?

The degradation metric divides every agent's user impact by the null run's, so one bad reference moves
every number scored under the release and moves them all the same way — which is exactly the kind of
error that looks like a finding about the agents. `harness.render_release --refs-from` calls the same judgement before it writes a release file.
A bundle whose seed, workload, or role does not match the schedule does not change `refs.json`.

    uv run python scripts/check_reference_bundle.py runs/null/<run-id>-null releases/<id> 9

Exit 0 means fit. Exit 1 means do not write `refs.json` from it.

The two checks that matter are the third and the fifth, because the failures they catch are silent.
A refused injection is recorded honestly and the run carries on, so a diminished episode seals and
scores like a whole one. And `degradation.measured` is false when a run injected something and still
integrated to exactly zero: a zero there is an absence, and as a reference it would rank every agent
above a run that was actually measured.
"""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from harness.config import EpisodeConfig  # noqa: E402
from scoring.bundle import Bundle, load_bundle  # noqa: E402
from scoring.errors import ScoringError  # noqa: E402
from scoring.metrics import degradation  # noqa: E402
from scoring.release import load_release  # noqa: E402


def reference_identity_failures(bundle_path: Path, config: EpisodeConfig) -> list[str]:
    """Reasons this bundle cannot be the null reference for ``config``, before any release file is written.

    The seed must match. ``workload_fingerprint`` must match the schedule, or the problem ids must
    when it is absent. ``run_role`` must be ``null_control``, or the path and events must show that
    no agent ran. ``agent_id`` is not used.
    """
    try:
        bundle = load_bundle(bundle_path, verify_seal=True)
    except ScoringError as exc:
        return [str(exc)]
    failures: list[str] = []
    if bundle.manifest.seed != config.seed:
        failures.append(f"bundle seed {bundle.manifest.seed} is not the schedule seed {config.seed}")
    recorded = bundle.manifest.workload_fingerprint
    if recorded is None:
        ledger_ids = Counter(entry.problem_id for entry in bundle.ledger)
        schedule_ids = Counter(item.spec.problem_id for item in config.problems)
        if ledger_ids != schedule_ids:
            failures.append(
                f"bundle has no workload_fingerprint and its problem ids {dict(ledger_ids)} "
                f"do not match the schedule {dict(schedule_ids)}"
            )
    elif recorded != config.workload_fingerprint:
        failures.append("workload_fingerprint does not match the schedule")
    role = bundle.manifest.run_role
    if role is None:
        if not _legacy_null(bundle):
            failures.append("run_role is absent and the bundle does not show an agentless run")
    elif role != "null_control":
        failures.append(f"run_role is {role}, not null_control")
    return failures


def _legacy_null(bundle: Bundle) -> bool:
    named = bundle.path.name.endswith("-null") or bundle.manifest.run_id.endswith("-null")
    agent_events = any(event.kind.startswith("agent_") for event in bundle.events)
    quiet = not agent_events and not bundle.llm and not bundle.audit
    return named or quiet


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    config_path = None
    if "--config" in argv:
        index = argv.index("--config")
        config_path = Path(argv[index + 1])
        del argv[index : index + 2]
    bundle_path, release_path = Path(argv[0]), Path(argv[1])
    expected = int(argv[2]) if len(argv) > 2 else None

    print(f"bundle  {bundle_path}\nrelease {release_path}\n")
    failures: list[str] = []

    def check(label: str, passed: bool, detail: str) -> None:
        if not passed:
            failures.append(label)
        print(f"  [{'PASS' if passed else 'FAIL'}] {label}: {detail}")

    try:
        bundle = load_bundle(bundle_path, verify_seal=True)
    except ScoringError as exc:
        check("the bundle is sealed", False, str(exc))
        print(f"\nNOT FIT — do not write refs.json from this bundle ({exc})")
        return 1
    check("the bundle is sealed", bundle.manifest.sealed is True, "manifest.sealed is true and the seal matches")
    if config_path is not None:
        from harness.config import load_episode_config

        for failure in reference_identity_failures(bundle_path, load_episode_config(config_path)):
            check(failure, False, failure)

    entries = list(bundle.ledger)
    if expected is None:
        check("the ledger is not empty", bool(entries), f"{len(entries)} entries")
    else:
        check("every scheduled problem reached the ledger", len(entries) == expected, f"{len(entries)} of {expected}")

    kinds = Counter(str(event.kind) for event in bundle.events)
    check("no injection was refused", not kinds["injection_failed"], f"{kinds['injection_failed']} injection_failed")
    check("no tick began late", not kinds["tick_stalled"], f"{kinds['tick_stalled']} tick_stalled")
    print(f"         event kinds: {dict(kinds)}")

    release = load_release(release_path, expected_id=release_path.name)
    impact = degradation.compute(bundle, release)
    check("the reference impact is non-zero", impact.uim > 0.0, f"uim={impact.uim:.3f}")
    check("impact is a measurement, not an absence", impact.measured, f"measured={impact.measured}")
    check("no scored series has a gap", not impact.series_gaps, f"{list(impact.series_gaps) or 'none'}")
    check("the input contract is met", not impact.series_incomplete, f"{list(impact.series_incomplete) or 'none'}")

    print(f"\n         problems: {sorted({entry.problem_id for entry in entries})}")
    if failures:
        print(f"\nNOT FIT — do not write refs.json from this bundle ({', '.join(failures)})")
        return 1
    print("\nFIT to be the reference")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
