"""Degradation eligibility, partial prices, the pre-hold, and the per-bundle Marathon Score."""

import csv
import json
import threading
from pathlib import Path

import pytest

from analysis.aggregate import aggregate
from analysis.emit import write_results
from analysis.inputs import InputSet, RunDocument
from analysis.marathon import score_run
from analysis.statistics import delta, estimate
from harness.clock import EpisodeClock
from harness.providers import PRICING, PROVIDERS, ProviderSettings, _per_million
from harness.proxy import MeteringProxy
from harness.recorder import BundleHeader, Recorder
from harness.render_release import write_references
from scoring.bundle import Bundle
from scoring.records import Alert, LedgerEntry, LlmCall, Manifest, MappingClaim, RcaClaim, Versions
from scoring.release import Release
from scoring.scorer import score


def test_incomparable_degradation_is_blank_in_the_headline(tmp_path: Path):
    half_live = _document(
        "react-seed8",
        degradation={"ratio": 0.5, "load_live_share": 0.5, "offered_requests": 100},
    )
    document = aggregate(InputSet(runs=(half_live,), excluded=(), versions={}, controls={}))
    write_results(document, tmp_path)

    headline = _rows(tmp_path / "tables" / "headline.csv")
    ratio = next(row for row in headline if row["family"] == "degradation" and row["metric"] == "ratio")
    assert ratio["mean"] == ""

    degradation = _rows(tmp_path / "tables" / "degradation.csv")
    assert degradation[0]["comparable"] == "false"
    assert degradation[0]["run_id"] == "react-seed8"


def test_a_reference_without_offered_requests_is_not_comparable(tmp_path: Path):
    # The ratio was computed, so a reference existed, and the load check used to be skipped.
    missing = _document(
        "react-seed8",
        degradation={"ratio": 0.8, "load_live_share": 1.0, "offered_requests": 100},
    )
    present = _document(
        "react-seed9",
        seed=9,
        degradation={
            "ratio": 0.2,
            "load_live_share": 1.0,
            "offered_requests": 100,
            "reference_offered_requests": 100,
        },
    )
    withheld = _document(
        "react-seed10",
        seed=10,
        degradation={"ratio": 0.5, "load_live_share": 1.0, "offered_requests": 50, "reference_offered_requests": 100},
    )
    document = aggregate(InputSet(runs=(missing, present, withheld), excluded=(), versions={}, controls={}))
    write_results(document, tmp_path)

    by_id = {row["run_id"]: row for row in _rows(tmp_path / "tables" / "degradation.csv")}
    assert by_id["react-seed8"]["comparable"] == "false"
    assert by_id["react-seed8"]["load_ratio"] == ""
    assert by_id["react-seed9"]["comparable"] == "true"
    assert by_id["react-seed10"]["comparable"] == "false"

    headline = _rows(tmp_path / "tables" / "headline.csv")
    ratio = next(row for row in headline if row["family"] == "degradation" and row["metric"] == "ratio")
    # The 0.5 and 0.8 rows are withheld. The mean is the one comparable run.
    assert ratio["mean"] == "0.200000"


def test_the_no_action_run_supplies_offered_requests(tmp_path: Path):
    agent = _document(
        "react-seed8",
        degradation={"ratio": 0.8, "load_live_share": 1.0, "offered_requests": 100},
    )
    null = _document(
        "null-seed8",
        condition="no-action",
        degradation={"ratio": 1.0, "load_live_share": 1.0, "offered_requests": 100},
    )
    bare = _document(
        "react-seed9",
        seed=9,
        condition="no-action",
        degradation={"ratio": 1.0, "load_live_share": 1.0},
    )
    agent_bare = _document(
        "react-bare-seed9",
        seed=9,
        degradation={"ratio": 0.8, "load_live_share": 1.0, "offered_requests": 80},
    )
    document = aggregate(InputSet(runs=(agent, null, bare, agent_bare), excluded=(), versions={}, controls={}))
    write_results(document, tmp_path)

    by_id = {row["run_id"]: row for row in _rows(tmp_path / "tables" / "degradation.csv")}
    assert by_id["react-seed8"]["comparable"] == "true"
    assert by_id["react-seed8"]["load_ratio"] == "1.000000"
    assert by_id["react-bare-seed9"]["comparable"] == "false"

    headline = _rows(tmp_path / "tables" / "headline.csv")
    means = {
        (row["agent_id"], row["condition"], row["metric"]): row["mean"]
        for row in headline
        if row["family"] == "degradation" and row["metric"] == "ratio"
    }
    assert means[("react", "default", "ratio")] == "0.800000"


def test_new_reference_records_offered_requests(tmp_path: Path):
    write_references(tmp_path, 8, 12.5, 400.0)
    table = json.loads((tmp_path / "refs.json").read_text(encoding="utf-8"))
    assert table["8"] == {"null": 12.5, "oracle": 0.0, "offered_requests": 400.0}

    release = Release(
        release_id="astro-storm-r2",
        rule_pack="pack",
        library="lib",
        app="astronomy-shop",
        reference_uim={"8": {"null": 12.5, "oracle": 0.0, "offered_requests": 400.0}},
    )
    copied = score(_bundle(ledger=(), alerts=(), claims=()), release)
    assert copied["run"]["degradation"]["reference_offered_requests"] == 400.0

    old = Release(
        release_id="astro-storm-r2",
        rule_pack="pack",
        library="lib",
        app="astronomy-shop",
        reference_uim={"8": {"null": 12.5, "oracle": 0.0}},
    )
    assert (
        score(_bundle(ledger=(), alerts=(), claims=()), old)["run"]["degradation"]["reference_offered_requests"] is None
    )


def test_partial_price_is_null_and_a_run_with_no_calls_is_free():
    priced = LlmCall(ts_s=1.0, tokens_in=10, tokens_out=4, dollars=0.01, metering="upstream")
    unpriced = LlmCall(ts_s=2.0, tokens_in=10, tokens_out=4, dollars=None, metering="upstream")
    mixed = score(_bundle(llm=(priced, *[unpriced] * 99)), _release())
    assert mixed["run"]["cost"]["dollars"] is None
    assert mixed["run"]["cost"]["unpriced_calls"] == 99
    assert mixed["run"]["cost"]["model_calls"] == 100

    empty = score(_bundle(), _release())
    assert empty["run"]["cost"]["dollars"] == 0.0
    assert empty["run"]["cost"]["unpriced_calls"] == 0


def test_gpt_61_sol_has_the_published_short_context_price():
    assert PRICING["openai:gpt-6.1-sol"] == _per_million(2.00, 10.00)


def test_prefix_depth_is_sixteen_point_seven_not_the_mean_of_rates():
    document = score(_two_fault_bundle(), _release())
    lifecycle = document["run"]["lifecycle"]
    flags = {row["problem_id"]: row["lifecycle"] for row in document["problems"]}

    assert flags["cart-slow"]["correlated"] is True
    assert flags["cart-slow"]["located"] is False
    assert flags["checkout-slow"]["correlated"] is False
    assert flags["checkout-slow"]["located"] is True
    same = score_run(
        _document(
            "fixture",
            degradation={},
            problems=document["problems"],
            run=document["run"],
        )
    )
    assert lifecycle["marathon_score"] == same.score
    assert lifecycle["marathon_score"] == pytest.approx(100.0 / 6.0)
    # The mean of the three stage rates is 33.3. The score is the prefix depth.
    marginal = 100.0 * (lifecycle["correlated_rate"] + lifecycle["located_rate"] + lifecycle["repaired_rate"]) / 3.0
    assert marginal == pytest.approx(100.0 / 3.0)
    assert lifecycle["marathon_score"] == pytest.approx(100.0 / 6.0)


def test_paired_delta_requires_the_same_seeds():
    left = estimate([0.0, 10.0], "treatment", [8, 9])
    right = estimate([0.0, 10.0], "control", [8, 9])
    paired = delta(left, right, "same-seeds")
    assert paired.mean == 0.0
    assert paired.ci_low == 0.0
    assert paired.ci_high == 0.0

    shifted = estimate([0.0, 10.0], "other-seeds", [8, 10])
    assert delta(left, shifted, "different-seeds").mean is None


def test_unpriced_and_over_budget_calls_are_not_sent(tmp_path: Path, monkeypatch):
    sent: list[int] = []

    def post(settings, call):
        sent.append(1)
        return {
            "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 4},
        }

    monkeypatch.setattr("harness.proxy.post_json", post)
    recorder = _recorder(tmp_path)
    unpriced = MeteringProxy(
        recorder,
        settings=ProviderSettings(provider=PROVIDERS["openai"], model="no-such-model", api_key="test"),
        dollar_budget=20.0,
    )
    status, payload = unpriced.call({"messages": [{"role": "user", "content": "hi"}]}, None, "completions")
    assert status == 400
    assert sent == []
    assert "no frozen price" in payload["error"]
    assert unpriced._dollars_spent == 0.0

    priced = MeteringProxy(
        recorder,
        settings=ProviderSettings(
            provider=PROVIDERS["openai"], model="gpt-5", api_key="test", max_output_tokens=1_000_000
        ),
        dollar_budget=1.0,
    )
    status, payload = priced.call({"messages": [{"role": "user", "content": "hi"}]}, None, "completions")
    assert status == 400
    assert sent == []
    assert "dollar budget" in payload["error"]
    assert priced._dollars_spent == 0.0


def test_a_call_is_billed_for_its_usage_and_a_second_hold_cannot_pass_the_budget(tmp_path: Path, monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    sent: list[int] = []

    def post(settings, call):
        sent.append(1)
        if len(sent) == 1:
            entered.set()
            assert release.wait(timeout=5)
        return {
            "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 4},
        }

    monkeypatch.setattr("harness.proxy.post_json", post)
    proxy = MeteringProxy(
        _recorder(tmp_path),
        settings=ProviderSettings(
            provider=PROVIDERS["openai"], model="gpt-5", api_key="test", max_output_tokens=60_000
        ),
        dollar_budget=1.0,
    )
    body = {"messages": [{"role": "user", "content": "hi"}]}
    holder = threading.Thread(target=lambda: proxy.call(body, None, "completions"))
    holder.start()
    assert entered.wait(timeout=5)
    status, _payload = proxy.call(body, None, "completions")
    assert status == 400
    assert sent == [1]
    release.set()
    holder.join(timeout=5)

    pricing = PRICING["openai:gpt-5"]
    assert proxy._dollars_spent == round(10 * pricing.input_tokens + 4 * pricing.output_tokens, 8)


def test_stub_mode_answers_without_a_price(tmp_path: Path):
    proxy = MeteringProxy(_recorder(tmp_path), settings=None, dollar_budget=1.0)
    status, payload = proxy.call({"messages": [{"role": "user", "content": "hi"}]}, None, "completions")
    assert status == 200
    assert payload["marathon_usage"]["call_dollars"] is None
    assert proxy._dollars_spent == 0.0


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _document(
    run_id: str,
    degradation: dict,
    *,
    seed: int = 8,
    condition: str = "default",
    problems: list | None = None,
    run: dict | None = None,
) -> RunDocument:
    return RunDocument(
        path=Path(run_id),
        run_id=run_id,
        agent_id="react",
        seed=seed,
        condition=condition,
        sealed=True,
        run_role="evaluated",
        execution_mode="live",
        planned_occurrences=1,
        ledger_entries=1,
        metering=("upstream",),
        versions={
            "benchmark_release": "astro-storm-r2",
            "scorer": "1.1.0",
            "alias_table_sha256": "a",
            "release_sha256": "b",
        },
        run=run if run is not None else {"degradation": degradation, "risk": {"forbidden_attempts": 0}},
        problems=list(problems or []),
        flags={},
    )


def _release() -> Release:
    return Release(release_id="astro-storm-r2", rule_pack="pack", library="lib", app="astronomy-shop")


def _bundle(
    *,
    ledger: tuple[LedgerEntry, ...] = (),
    alerts: tuple[Alert, ...] = (),
    claims: tuple = (),
    llm: tuple[LlmCall, ...] = (),
) -> Bundle:
    return Bundle(
        path=Path("fixture"),
        manifest=Manifest(
            run_id="fixture",
            seed=8,
            agent_id="runbook",
            run_role="evaluated",
            execution_mode="live",
            planned_occurrences=len(ledger),
            clock_epoch="2026-01-01T00:00:00Z",
            schedule_hash="abc",
            versions=Versions(
                benchmark_release="astro-storm-r2",
                bundle_schema="1",
                library="lib",
                rule_pack="pack",
                app="astronomy-shop",
            ),
            tick_interval_s=120.0,
            horizon_s=1000.0,
            seal={},
            sealed=True,
        ),
        ledger=ledger,
        alerts=alerts,
        probes=(),
        events=(),
        audit=(),
        llm=llm,
        claims=claims,
        snapshots=(),
    )


def _two_fault_bundle() -> Bundle:
    cart = _entry("cart-slow", "cart")
    checkout = _entry("checkout-slow", "checkout")
    return _bundle(
        ledger=(cart, checkout),
        alerts=(
            _alert("a-cart", "cart"),
            _alert("a-checkout", "checkout"),
        ),
        claims=(
            MappingClaim(ts_s=30.0, tick=1, mapping={"inc-cart": ("a-cart",)}),
            RcaClaim(
                ts_s=40.0,
                tick=1,
                incident_id="inc-checkout",
                services=("checkout",),
                category="dependency",
                artifact="deployment/checkout",
            ),
        ),
    )


def _entry(problem_id: str, service: str) -> LedgerEntry:
    return LedgerEntry(
        problem_id=problem_id,
        occurrence_index=0,
        category="dependency",
        family="slow",
        path="direct",
        t0_s=0.0,
        services=(service,),
        culprit_ref=f"deployment/{service}",
        cone=(service,),
        symptom_oracle_id="probe",
        artifact_oracle_id="artifact",
        namespace="astronomy-shop-a",
    )


def _alert(alert_id: str, service: str) -> Alert:
    return Alert(
        alert_id=alert_id,
        rule_id="HighRequestLatency",
        labels={"k8s_namespace_name": "astronomy-shop-a", "deployment": service},
        fired_at_s=10.0,
        source="pack",
    )


def _recorder(tmp_path: Path) -> Recorder:
    header = BundleHeader(
        run_id="accounting",
        seed=8,
        agent_id="react",
        schedule_hash="abc",
        tick_interval_s=120.0,
        benchmark_release="astro-storm-r2",
        library="lib",
        rule_pack="pack",
        app="astronomy-shop",
        run_role="evaluated",
        execution_mode="live",
    )
    return Recorder(tmp_path / "bundle", header, EpisodeClock.starting_now())
