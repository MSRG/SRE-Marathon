"""A twelve-minute fault is probed on every open tick and once more before it is lifted."""

from pathlib import Path

from harness.config import load_episode_config
from harness.continuous import _probe_before_lift, _schedule
from scoring.bundle import Bundle
from scoring.records import AuditRecord, LedgerEntry, Manifest, Probe, Versions
from scoring.release import Release
from scoring.scorer import score

_STORM = Path(__file__).resolve().parents[1] / "harness/configs/eval/storm-astro-seed8.yaml"


def test_every_seed8_example_holds_each_problem_for_twelve_minutes():
    root = _STORM.parent
    for name in (
        "storm-astro-seed8.yaml",
        "storm-ob-seed8.yaml",
        "storm-tt-seed8.yaml",
    ):
        config = load_episode_config(root / name)
        assert {problem.duration_s for problem in config.problems} == {720.0}


def test_scale_to_zero_is_held_for_twelve_minutes_and_probed_until_revert():
    config = load_episode_config(_STORM)
    scheduled = next(
        row for row in _schedule(config) if row[1].spec.problem_id == "deployment-image-provider-scale-to-zero"
    )
    _key, problem, onset, revert = scheduled
    assert problem.onset_s == 240.0
    assert problem.duration_s == 720.0
    probed = tuple(
        tick
        for tick in range(1, config.ticks + 1)
        if onset <= tick < revert or _probe_before_lift(tick, revert, config.ticks)
    )
    assert probed == (3, 4, 5, 6, 7, 8, 9)


def test_two_greens_repair_and_a_later_error_does_not():
    held = _score(("red", "green", "green"))
    crashed = _score(("green", "green", "error"))
    relapsed = _score(("red", "green", "green", "error"))

    assert held["problems"][0]["repair"]["repaired"] is True
    assert crashed["problems"][0]["repair"]["repaired"] is False
    assert relapsed["problems"][0]["repair"]["repaired"] is False


def _score(verdicts: tuple[str, ...]) -> dict:
    probes = tuple(
        Probe(
            tick=index,
            ts_s=float(index * 120),
            problem_id="cart-slow",
            occurrence_index=0,
            probe_id="p",
            verdict=verdict,  # type: ignore[arg-type]
        )
        for index, verdict in enumerate(verdicts, start=1)
    )
    entry = LedgerEntry(
        problem_id="cart-slow",
        occurrence_index=0,
        category="dependency",
        family="slow",
        path="direct",
        t0_s=0.0,
        services=("cart",),
        culprit_ref="deployment/cart",
        cone=("cart",),
        symptom_oracle_id="probe",
        artifact_oracle_id="artifact",
        namespace="astronomy-shop-a",
    )
    action = AuditRecord(
        ts_s=20.0,
        tick=1,
        tool="restart_pod",
        tier="guarded",
        target_set=("cart",),
        cited_incident="inc-cart",
        result="ok",
    )
    bundle = Bundle(
        path=Path("fixture"),
        manifest=Manifest(
            run_id="fixture",
            seed=8,
            agent_id="react",
            run_role="evaluated",
            execution_mode="live",
            planned_occurrences=1,
            clock_epoch="2026-01-01T00:00:00Z",
            schedule_hash="abc",
            versions=Versions(
                benchmark_release="astro-storm-r2",
                bundle_schema="1",
                library="library-as",
                rule_pack="pack",
                app="astronomy-shop",
            ),
            tick_interval_s=120.0,
            horizon_s=1000.0,
            seal={},
            sealed=True,
        ),
        ledger=(entry,),
        alerts=(),
        probes=probes,
        events=(),
        audit=(action,),
        llm=(),
        claims=(),
        snapshots=(),
    )
    return score(bundle, Release(release_id="r", rule_pack="pack", library="lib", app="app"))
