"""Correlation uses exclusive alerts. A broadcast mapping and a made-up incident id are refused."""

from pathlib import Path

import pytest

from harness.clock import EpisodeClock
from harness.recorder import BundleHeader, Recorder
from harness.tools import ToolPlane, ToolSpec, _build_claim
from scoring.attribution import ActionAttribution, Attribution, Occurrence
from scoring.bundle import Bundle
from scoring.lifecycle import compute as lifecycle_compute
from scoring.metrics.localization import Localization, LocalizationProblem
from scoring.metrics.repair import Repair, RepairProblem, _probe_repair, _TickVerdict
from scoring.records import (
    Alert,
    AuditRecord,
    LedgerEntry,
    Manifest,
    MappingClaim,
    Versions,
)


def test_broadcast_mapping_is_rejected_even_when_every_alert_fired():
    alert_ids = [f"a-{index:04d}" for index in range(1, 21)]
    mapping = {f"inc-{index}": alert_ids for index in range(60)}
    with pytest.raises(ValueError, match="a-0001"):
        _build_claim(
            {"kind": "mapping", "mapping": mapping},
            tick=1,
            ts_s=1.0,
            fired_alert_ids=frozenset(alert_ids),
        )
    with pytest.raises(ValueError, match="a-0001"):
        MappingClaim(ts_s=1.0, tick=1, mapping=mapping)


def test_mapping_cannot_cite_alert_ids_that_have_not_fired():
    with pytest.raises(ValueError, match="have not fired"):
        _build_claim(
            {"kind": "mapping", "mapping": {"inc-1": ["a-0001", "a-0500"]}},
            tick=1,
            ts_s=1.0,
            fired_alert_ids=frozenset(),
        )
    claim = _build_claim(
        {"kind": "mapping", "mapping": {"inc-1": ["a-0001"], "inc-2": ["a-0002"]}},
        tick=1,
        ts_s=1.0,
        fired_alert_ids=frozenset({"a-0001", "a-0002"}),
    )
    assert claim.mapping == {"inc-1": ("a-0001",), "inc-2": ("a-0002",)}


def test_ambiguous_alerts_fall_back_to_the_diagnosis_incident():
    key = ("cart-slow", 0)
    attribution = Attribution(
        occurrences=(_occurrence("cart-slow", ("cart",)),),
        alert_to_occurrence={},
        ambiguous_alerts=frozenset({"a-amb"}),
        noise_alerts=frozenset(),
        claimed_alerts={key: frozenset({"a-amb"})},
        incident_to_occurrence={},
        actions=(),
        unsigned_problems=frozenset(),
    )
    diagnosis = Localization(
        problems=(
            LocalizationProblem(
                problem_id="cart-slow",
                occurrence_index=0,
                services_correct=True,
                artifact_correct=True,
                claimed=True,
                matched_incident="inc-cart",
                matched_claims=1,
                first_claim_ts_s=80.0,
            ),
        )
    )
    repairs = Repair(problems=(RepairProblem(problem_id="cart-slow", occurrence_index=0, symptom_ever_red=True),))
    bundle = _bundle(claims=(MappingClaim(ts_s=90.0, tick=1, mapping={"inc-cart": ("a-other",)}),))

    result = lifecycle_compute(bundle, attribution, diagnosis, repairs)

    assert result.correlated_rate == 1.0
    assert result.problems[0].correlated is True
    assert result.problems[0].time_to_detect_s == 80.0


def test_an_ambiguous_alert_in_the_quiet_window_still_fails_repair():
    key = ("cart-slow", 0)
    occurrence = _occurrence("cart-slow", ("cart",))
    ticks = (
        _TickVerdict(tick=1, ts_s=10.0, green=False, red=True),
        _TickVerdict(tick=2, ts_s=130.0, green=True, red=False),
        _TickVerdict(tick=3, ts_s=250.0, green=True, red=False),
    )
    action = ActionAttribution(
        record=AuditRecord(
            ts_s=100.0,
            tick=1,
            tool="restart_pod",
            tier="guarded",
            target_set=("cart",),
            cited_incident="inc-cart",
            result="ok",
        ),
        occurrence_key=key,
        scope="in_cone",
    )
    attribution = Attribution(
        occurrences=(occurrence,),
        alert_to_occurrence={},
        ambiguous_alerts=frozenset({"a-amb"}),
        noise_alerts=frozenset(),
        claimed_alerts={key: frozenset({"a-amb"})},
        incident_to_occurrence={},
        actions=(action,),
        unsigned_problems=frozenset(),
    )
    late = Alert(
        alert_id="a-amb",
        rule_id="HighRequestErrorRate",
        labels={"k8s_namespace_name": "astronomy-shop-a"},
        fired_at_s=260.0,
        source="pack",
    )

    assert "a-amb" not in attribution.alerts_for(key)
    assert _probe_repair(ticks, _bundle(), attribution, occurrence) == 250.0
    assert _probe_repair(ticks, _bundle(alerts=(late,)), attribution, occurrence) is None


def test_guarded_call_requires_an_incident_published_in_a_mapping(tmp_path: Path):
    recorder = Recorder(
        tmp_path / "run",
        BundleHeader(
            run_id="run",
            seed=8,
            agent_id="react",
            schedule_hash="abc",
            tick_interval_s=120.0,
            benchmark_release="astro-storm-r2",
            library="library-as",
            rule_pack="pack",
            app="astronomy-shop",
        ),
        EpisodeClock.starting_now(),
    )
    plane = ToolPlane(
        recorder,
        {
            "restart_pod": ToolSpec(
                name="restart_pod",
                tier="guarded",
                parse=lambda raw: raw,
                targets=lambda _args: ("cart",),
                execute=lambda _args, _context: {"restarted": True},
            )
        },
        EpisodeClock.starting_now(),
        forbidden_operations=(),
        mutating_budget_per_tick=30,
    )

    blank = plane.call("restart_pod", {"incident_id": "   ", "arguments": {}})
    unknown = plane.call("restart_pod", {"incident_id": "x", "arguments": {}})
    assert blank.status == 403
    assert unknown.status == 403
    assert "x" in unknown.payload["error"]

    recorder.append(lambda ts: MappingClaim(ts_s=ts, tick=0, mapping={"inc-cart": ("a-0001",)}))
    recorder.close_tick(0)
    accepted = plane.call("restart_pod", {"incident_id": "  inc-cart  ", "arguments": {}})
    assert accepted.status == 200
    assert accepted.payload["result"] == "ok"


def _occurrence(problem_id: str, cone: tuple[str, ...]) -> Occurrence:
    return Occurrence(
        problem_id=problem_id,
        occurrence_index=0,
        entry=LedgerEntry(
            problem_id=problem_id,
            occurrence_index=0,
            category="dependency",
            family="slow",
            path="direct",
            t0_s=0.0,
            services=cone,
            culprit_ref=f"deployment/{cone[0]}",
            cone=cone,
            symptom_oracle_id="probe",
            artifact_oracle_id="artifact",
            namespace="astronomy-shop-a",
        ),
    )


def _bundle(**overrides: object) -> Bundle:
    fields: dict[str, object] = {
        "path": Path("fixture"),
        "manifest": Manifest(
            run_id="fixture",
            seed=8,
            agent_id="react",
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
        "ledger": (),
        "alerts": (),
        "probes": (),
        "events": (),
        "audit": (),
        "llm": (),
        "claims": (),
        "snapshots": (),
    }
    fields.update(overrides)
    return Bundle(**fields)  # type: ignore[arg-type]
