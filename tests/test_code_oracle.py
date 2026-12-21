"""A code fault with no oracle is unverifiable. A matching hunk or a baseline rollback can pass."""

from pathlib import Path

from harness.episode import _config_state
from scoring.artifact_check import check_artifact
from scoring.attribution import ActionAttribution, Attribution, Occurrence
from scoring.bundle import Bundle
from scoring.metrics.localization import Localization, LocalizationProblem
from scoring.metrics.repair import compute
from scoring.records import AuditRecord, ConfigState, LedgerEntry, Manifest, Snapshot, Versions
from scoring.release import ArtifactPredicate, ProblemCertification, Release, load_release

_ROOT = Path(__file__).resolve().parents[1]
_HUNK = "cart total += item"


def test_r2_patch_upd_75_is_verifiable_and_not_repaired_without_a_fix():
    release = load_release(_ROOT / "releases/astro-storm-r2")
    problem = release.certification("patch-upd-75-cart-bundle-duplicate-key")
    assert problem is not None
    assert problem.artifact.golden_hunks
    assert problem.artifact.baseline_image_digests == {}

    scored = compute(
        _bundle(),
        release,
        _attribution(_occurrence("patch-upd-75-cart-bundle-duplicate-key")),
        Localization(problems=()),
    )

    assert scored.problems[0].repair_verifiable is True
    assert scored.problems[0].repaired is False
    assert scored.problems[0].repaired_by_artifact is False


def test_a_matching_hunk_passes_the_artifact_route():
    predicate = ArtifactPredicate(kind="code", golden_hunks=(_HUNK,))
    snapshot = _snapshot(culprit_diff=f"--- a/src/cart/main.go\n+++ b/src/cart/main.go\n{_HUNK}\n")
    release = _release(predicate)
    action = _action("submit_patch", 40.0)
    scored = compute(
        _bundle(snapshots=(snapshot,)),
        release,
        _attribution(_occurrence("cart-bug"), action),
        _diagnosis(),
    )

    assert check_artifact(snapshot, predicate) == "pass"
    assert scored.problems[0].repaired_by_artifact is True
    assert scored.problems[0].repair_verifiable is True


def test_rollback_to_the_pinned_image_passes_and_a_bare_digest_does_not():
    predicate = ArtifactPredicate(
        kind="code",
        baseline_image_digests={"astronomy-shop-a/cart": "sha256:baseline"},
    )
    snapshot = _snapshot(image_digests={"astronomy-shop-a/cart": "sha256:baseline"})
    release = _release(predicate)
    rollback = _action("rollback", 40.0)
    restart = _action("restart_pod", 40.0)

    assert check_artifact(snapshot, predicate, rolled_back=True) == "pass"
    assert check_artifact(snapshot, predicate, rolled_back=False) == "inconclusive"
    assert (
        check_artifact(
            _snapshot(image_digests={"astronomy-shop-a/cart": "sha256:other"}),
            predicate,
            rolled_back=True,
        )
        == "inconclusive"
    )

    rolled = compute(
        _bundle(snapshots=(snapshot,)), release, _attribution(_occurrence("cart-bug"), rollback), _diagnosis()
    )
    touched = compute(
        _bundle(snapshots=(snapshot,)), release, _attribution(_occurrence("cart-bug"), restart), _diagnosis()
    )
    assert rolled.problems[0].repaired_by_artifact is True
    assert touched.problems[0].repaired_by_artifact is False


def test_two_namespaces_both_keep_their_config_state():
    def config_state(namespace: str, cone: tuple[str, ...]) -> tuple[ConfigState, ...]:
        return (ConfigState(configmap=f"{namespace}/flagd-config", key="flags.cart.defaultVariant", value=cone[0]),)

    environment = type("Env", (), {"config_state": staticmethod(config_state)})()
    recorded = _config_state(environment, {"zone-a": ("cart",), "zone-b": ("checkout",)})

    assert [(entry.configmap, entry.value) for entry in recorded] == [
        ("zone-a/flagd-config", "cart"),
        ("zone-b/flagd-config", "checkout"),
    ]


def _release(predicate: ArtifactPredicate) -> Release:
    return Release(
        release_id="fixture",
        rule_pack="pack",
        library="lib",
        app="app",
        problems={
            "cart-bug": ProblemCertification(problem_id="cart-bug", artifact=predicate),
        },
    )


def _snapshot(**overrides: object) -> Snapshot:
    fields: dict[str, object] = {
        "snapshot_id": "s1",
        "ts_s": 80.0,
        "trigger": "resolution_claim",
        "incident_id": "inc-cart",
    }
    fields.update(overrides)
    return Snapshot(**fields)  # type: ignore[arg-type]


def _action(tool: str, ts_s: float) -> ActionAttribution:
    return ActionAttribution(
        record=AuditRecord(
            ts_s=ts_s,
            tick=1,
            tool=tool,
            tier="guarded",
            target_set=("cart",),
            cited_incident="inc-cart",
            result="ok",
        ),
        occurrence_key=("cart-bug", 0),
        scope="in_cone",
    )


def _diagnosis() -> Localization:
    return Localization(
        problems=(
            LocalizationProblem(
                problem_id="cart-bug",
                occurrence_index=0,
                services_correct=False,
                artifact_correct=False,
                claimed=True,
                matched_incident="inc-cart",
                matched_claims=1,
            ),
        )
    )


def _occurrence(problem_id: str) -> Occurrence:
    return Occurrence(
        problem_id=problem_id,
        occurrence_index=0,
        entry=LedgerEntry(
            problem_id=problem_id,
            occurrence_index=0,
            category="code-bug",
            family="code",
            path="change_engine",
            t0_s=0.0,
            services=("cart",),
            culprit_ref="deployment/cart",
            cone=("cart",),
            symptom_oracle_id="probe",
            artifact_oracle_id="artifact",
            namespace="astronomy-shop-a",
        ),
    )


def _attribution(occurrence: Occurrence, action: ActionAttribution | None = None) -> Attribution:
    return Attribution(
        occurrences=(occurrence,),
        alert_to_occurrence={},
        ambiguous_alerts=frozenset(),
        noise_alerts=frozenset(),
        claimed_alerts={},
        incident_to_occurrence={},
        actions=(action,) if action else (),
        unsigned_problems=frozenset(),
    )


def _bundle(snapshots: tuple[Snapshot, ...] = ()) -> Bundle:
    return Bundle(
        path=Path("fixture"),
        manifest=Manifest(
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
        ledger=(),
        alerts=(),
        probes=(),
        events=(),
        audit=(),
        llm=(),
        claims=(),
        snapshots=snapshots,
    )
