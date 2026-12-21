"""A service label names one workload. A namespace-only alert still names none."""

from scoring.attribution import Attribution, Occurrence, _attribute_alerts
from scoring.entities import entity_of
from scoring.records import Alert, LedgerEntry
from scoring.release import Release


def test_service_name_is_the_entity_and_namespace_alone_is_not():
    latency = _alert(
        "a-latency",
        "HighRequestLatency",
        {"k8s_namespace_name": "astronomy-shop-a", "service_name": "cart"},
    )
    errors = _alert("a-errors", "HighRequestErrorRate", {"k8s_namespace_name": "astronomy-shop-a"})
    assert entity_of(latency, {}) == "cart"
    assert entity_of(errors, {}) is None
    assert entity_of(_alert("a-svc", "Lag", {"service": "cart"}), {}) == "cart"
    assert (
        entity_of(
            _alert("a-both", "HighRequestLatency", {"deployment": "frontend", "service_name": "cart"}),
            {},
        )
        == "frontend"
    )
    routed = _alert(
        "a-routed",
        "HighRequestLatency",
        {"service_name": "cart", "target": "/api/checkout"},
    )
    assert entity_of(routed, {"/api/checkout": "checkout"}) == "cart"


def test_a_cart_latency_alert_does_not_belong_to_the_overlapping_checkout_fault():
    cart = _occurrence("cart-slow", ("cart",))
    checkout = _occurrence("checkout-slow", ("checkout",))
    latency = _alert(
        "a-latency",
        "HighRequestLatency",
        {"k8s_namespace_name": "astronomy-shop-a", "service_name": "cart"},
    )
    errors = _alert("a-errors", "HighRequestErrorRate", {"k8s_namespace_name": "astronomy-shop-a"})
    release = Release(release_id="r", rule_pack="pack", library="lib", app="app")
    attributed = _attribute_alerts((latency, errors), (cart, checkout), release)
    attribution = Attribution(
        occurrences=(cart, checkout),
        alert_to_occurrence=attributed.attributed,
        ambiguous_alerts=attributed.ambiguous,
        noise_alerts=attributed.noise,
        claimed_alerts=attributed.claimed,
        incident_to_occurrence={},
        actions=(),
        unsigned_problems=frozenset(),
    )

    assert attribution.alerts_for(cart.key) == frozenset({"a-latency"})
    assert "a-latency" not in attribution.alerts_for(checkout.key)
    assert "a-latency" not in attribution.alerts_claimed_by(checkout.key)
    assert "a-errors" in attribution.alerts_claimed_by(cart.key)
    assert "a-errors" in attribution.alerts_claimed_by(checkout.key)
    assert "a-errors" not in attribution.alerts_for(cart.key)
    assert "a-errors" not in attribution.alerts_for(checkout.key)


def _alert(alert_id: str, rule_id: str, labels: dict[str, str]) -> Alert:
    return Alert(alert_id=alert_id, rule_id=rule_id, labels=labels, fired_at_s=10.0, source="pack")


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
