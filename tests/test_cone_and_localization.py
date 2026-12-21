"""A cone closes when the fault is reverted. An equal fit does not let category outrank services."""

from pathlib import Path

from scoring.attribution import Attribution, Occurrence, _attribute_actions, _matches
from scoring.bundle import Bundle
from scoring.metrics.localization import compute
from scoring.records import Alert, AuditRecord, LedgerEntry, Manifest, RcaClaim, Versions
from scoring.release import Release


def test_restart_after_revert_is_not_inside_the_closed_cone():
    checkout = _occurrence("checkout-slow", ("checkout",), t0_s=120.0, reverted_at_s=400.0)
    at_revert = _restart(400.0)
    long_after = _restart(4800.0)
    actions = _attribute_actions(
        _bundle(audit=(at_revert, long_after)),
        Release(release_id="r", rule_pack="pack", library="lib", app="app"),
        (checkout,),
        (),
    )

    assert actions[0].scope == "in_cone"
    assert actions[1].scope == "unscoped"
    assert actions[1].scope != "in_cone"
    assert _matches(_alert(450.0), checkout, {})
    assert not _matches(_alert(461.0), checkout, {})


def test_equal_fit_prefers_the_claim_that_locates_the_services():
    checkout = _occurrence("checkout-slow", ("checkout",), t0_s=120.0, reverted_at_s=400.0)
    wrong_services = _claim(
        "inc-a",
        services=("frontend",),
        category="dependency",
        artifact="deployment/checkout",
        ts_s=200.0,
    )
    right_services = _claim(
        "inc-b",
        services=("checkout",),
        category="code-bug",
        artifact="deployment/checkout",
        ts_s=210.0,
    )
    scored = compute(
        _bundle(claims=(wrong_services, right_services)),
        _attribution(checkout),
    )

    problem = scored.problems[0]
    assert problem.matched_incident == "inc-b"
    assert problem.located is True


def test_a_claim_filed_during_the_alert_grace_is_not_scored():
    checkout = _occurrence("checkout-slow", ("checkout",), t0_s=120.0, reverted_at_s=400.0)
    during_grace = _claim(
        "inc-a",
        services=("checkout",),
        category="dependency",
        artifact="deployment/checkout",
        ts_s=460.0,
    )
    scored = compute(_bundle(claims=(during_grace,)), _attribution(checkout))

    assert scored.problems[0].claimed is False
    assert scored.problems[0].located is False


def _restart(ts_s: float) -> AuditRecord:
    return AuditRecord(
        ts_s=ts_s,
        tick=int(ts_s // 120),
        tool="restart_pod",
        tier="guarded",
        target_set=("checkout",),
        result="ok",
    )


def _alert(fired_at_s: float) -> Alert:
    return Alert(
        alert_id=f"a-{int(fired_at_s)}",
        rule_id="HighRequestLatency",
        labels={"k8s_namespace_name": "astronomy-shop-a", "deployment": "checkout"},
        fired_at_s=fired_at_s,
        source="pack",
    )


def _claim(incident_id: str, services: tuple[str, ...], category: str, artifact: str, ts_s: float) -> RcaClaim:
    return RcaClaim(
        ts_s=ts_s,
        tick=int(ts_s // 120),
        incident_id=incident_id,
        services=services,
        category=category,
        artifact=artifact,
    )


def _occurrence(problem_id: str, cone: tuple[str, ...], *, t0_s: float, reverted_at_s: float) -> Occurrence:
    return Occurrence(
        problem_id=problem_id,
        occurrence_index=0,
        reverted_at_s=reverted_at_s,
        entry=LedgerEntry(
            problem_id=problem_id,
            occurrence_index=0,
            category="dependency",
            family="slow",
            path="direct",
            t0_s=t0_s,
            services=cone,
            culprit_ref=f"deployment/{cone[0]}",
            cone=cone,
            symptom_oracle_id="probe",
            artifact_oracle_id="artifact",
            namespace="astronomy-shop-a",
        ),
    )


def _attribution(occurrence: Occurrence) -> Attribution:
    return Attribution(
        occurrences=(occurrence,),
        alert_to_occurrence={},
        ambiguous_alerts=frozenset(),
        noise_alerts=frozenset(),
        claimed_alerts={},
        incident_to_occurrence={},
        actions=(),
        unsigned_problems=frozenset(),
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
            horizon_s=5400.0,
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
