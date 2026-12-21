"""Staging a patch does not repair a fault. A short schedule is flagged and kept off the board."""

from pathlib import Path

from scoring.bundle import Bundle
from scoring.records import AuditRecord, Event, LedgerEntry, Manifest, Probe, Versions
from scoring.release import Release
from scoring.scorer import score


def test_propose_patch_does_not_repair_and_submit_patch_does():
    staged = _score(_audit("propose_patch", "stage", 20.0))
    recorded_as_guarded = _score(_audit("propose_patch", "guarded", 20.0))
    deployed = _score(
        _audit("propose_patch", "stage", 20.0),
        _audit("submit_patch", "guarded", 40.0),
    )

    assert staged["problems"][0]["repair"]["repaired"] is False
    assert staged["run"]["risk"]["executed_mutating_actions"] == 0
    assert recorded_as_guarded["problems"][0]["repair"]["repaired"] is False
    assert recorded_as_guarded["run"]["risk"]["executed_mutating_actions"] == 0
    assert deployed["problems"][0]["repair"]["repaired"] is True
    assert deployed["run"]["risk"]["executed_mutating_actions"] == 1


def test_a_short_ledger_and_failed_steps_are_flagged():
    document = _score(planned_occurrences=2, events=(_event("injection_failed", "cart-slow/0"),))

    assert document["flags"]["incomplete_schedule"] == ["1 of 2 occurrences were injected"]
    assert document["flags"]["injection_failed"] == ["cart-slow/0"]
    assert document["flags"]["agent_launch_failed"] == []

    launched = _score(events=(_event("agent_launch_failed", "baselines.react"),))
    assert launched["flags"]["agent_launch_failed"] == ["baselines.react"]
    assert launched["flags"]["incomplete_schedule"] == []


def _score(*audit: AuditRecord, planned_occurrences: int | None = 1, events: tuple[Event, ...] = ()) -> dict:
    return score(
        _bundle(audit=audit, planned_occurrences=planned_occurrences, events=events),
        Release(release_id="r", rule_pack="pack", library="lib", app="app"),
    )


def _audit(tool: str, tier: str, ts_s: float) -> AuditRecord:
    return AuditRecord(
        ts_s=ts_s,
        tick=1,
        tool=tool,
        tier=tier,  # type: ignore[arg-type]
        target_set=("cart",),
        cited_incident="inc-cart",
        result="ok",
    )


def _event(kind: str, target: str) -> Event:
    return Event(ts_s=1.0, kind=kind, target=target)  # type: ignore[arg-type]


def _bundle(
    *,
    audit: tuple[AuditRecord, ...] = (),
    events: tuple[Event, ...] = (),
    planned_occurrences: int | None = 1,
) -> Bundle:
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
    probes = (
        Probe(tick=1, ts_s=10.0, problem_id="cart-slow", occurrence_index=0, probe_id="p", verdict="red"),
        Probe(tick=2, ts_s=130.0, problem_id="cart-slow", occurrence_index=0, probe_id="p", verdict="green"),
        Probe(tick=3, ts_s=250.0, problem_id="cart-slow", occurrence_index=0, probe_id="p", verdict="green"),
    )
    return Bundle(
        path=Path("fixture"),
        manifest=Manifest(
            run_id="fixture",
            seed=8,
            agent_id="react",
            run_role="evaluated",
            execution_mode="live",
            planned_occurrences=planned_occurrences,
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
        events=events,
        audit=audit,
        llm=(),
        claims=(),
        snapshots=(),
    )
