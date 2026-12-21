"""Certify a continuous schedule against the live build: measure each problem's alert signature.

**Not used by the current pipeline; kept for future use.** The pipeline renders its releases with
``harness/render_release.py``, and ``scripts/run_e2e.py`` runs this only when given ``--certify``.

For every problem in a scored schedule, this injects that problem alone, with no agent, and reads
back the alerts that actually fire, after excluding the alerts already firing at baseline. That set
of rule ids, per-rule label shapes and a timing window is the problem's *signature*. It then runs
the whole schedule with no agent and integrates the user-impact figure, which becomes the release's
no-action reference in ``refs.json``. The artifact predicate comes from the oracle library unchanged;
only the signature and the reference are measured.

The scorer does not read signatures: it attributes an alert to a fault through the ledger's own
cone, window and namespace. A signature is still useful as a measurement of what the frozen rule
pack can see. Before anything is written, the coverage invariant below refuses a release in which:

- a problem declared ``alert_silent`` fires an alert;
- a problem not declared silent fires none;
- two problems' signatures overlap so that one would claim every alert of the other, unless the
  library declares them ``shared_signature_with`` each other.

``AlertSignature.claims_everything`` is that containment test.

Each solo injection costs minutes of live cluster time, about 1.5 hours per application in all. So
the invariant is checked as each problem is measured rather than after the schedule, and every
measurement is persisted: a run that stops on a refusal resumes from where it stopped instead of
re-injecting what it already knew. The reference writer and the frozen-release guard are shared
with ``harness/render_release.py`` rather than copied.

Run as ``python -m harness.certify --config <schedule> --release-dir releases/<id>``.
"""

import argparse
import json
import logging
import sys
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from faults.app_inventory import inventory
from harness.config import EpisodeConfig, ScheduledProblem, load_episode_config
from harness.continuous import run_continuous_episode
from harness.episode import Environment, live_environment
from harness.errors import CoverageError, HarnessError
from harness.library import DECLARED_SILENT, SHARED_SIGNATURE, LibraryProblem, load_library
from harness.render_release import check_release_is_unwritten, write_references
from scoring.bundle import load_bundle
from scoring.errors import ScoringError
from scoring.metrics import degradation
from scoring.release import AlertSignature, Release, load_release

logger = logging.getLogger("marathon.harness.certify")

WINDOW_MARGIN_S = 60.0
"""Slack added past the last observed alert offset, so a signature window is not razor-thin."""

SIGNATURE_LABEL_KEYS = ("severity", "namespace", "k8s_namespace_name", "target")
"""Only these labels shape a signature."""

NAMESPACE_LABEL_KEYS = ("namespace", "k8s_namespace_name")
"""The two spellings of the same fact. kube-state-metrics says ``namespace``; the OpenTelemetry Collector says ``k8s_namespace_name``."""

MEASUREMENTS_FILE = "measurements.json"
"""Where measured signatures are persisted between runs, under ``--out``."""

DEFAULT_LIBRARY = "harness/configs/problems/library-as.yaml"


def certify(
    config: EpisodeConfig,
    make_environment: Callable[[EpisodeConfig], Environment],
    release: Release,
    release_dir: Path,
    library_path: str | Path,
    *,
    out_dir: Path,
    cert_ticks: int = 3,
    baseline_samples: int = 3,
    baseline_interval_s: float = 8.0,
    enforce_coverage: bool = True,
    resume: bool = True,
) -> None:
    """Write ``release_dir/problems/*.json`` and ``release_dir/refs.json`` for one schedule."""
    library = load_library(library_path)
    scheduled_ids = [scheduled.spec.problem_id for scheduled in config.problems]
    for problem_id in scheduled_ids:
        if problem_id not in library:
            raise KeyError(f"problem {problem_id} is not in the oracle library {library_path}")

    cache = _MeasurementCache(out_dir / MEASUREMENTS_FILE, config, enabled=resume)
    baseline = _baseline_alert_keys(make_environment(config), baseline_samples, baseline_interval_s)
    logger.info("baseline noise excluded from signatures: %s", sorted(baseline))

    # Signatures already in the release for problems this schedule does not re-measure.
    known = _release_signatures(release_dir, exclude=set(scheduled_ids))
    measured: dict[str, AlertSignature] = {}

    for scheduled in config.problems:
        problem_id = scheduled.spec.problem_id
        signature = cache.get(problem_id)
        if signature is None:
            signature = _measure_signature(config, scheduled, make_environment, release, out_dir, cert_ticks, baseline)
            cache.put(problem_id, signature)
        else:
            logger.info("reusing the persisted measurement for %s", problem_id)
        if enforce_coverage:
            _check_problem(problem_id, signature, known, library)
        measured[problem_id] = signature
        known[problem_id] = signature

    if enforce_coverage:
        _check_declared_collisions(measured, known, library)

    for problem_id, signature in measured.items():
        entry = library[problem_id]
        _write_certification(release_dir, problem_id, _certified_signature(signature, entry), entry)
        logger.info("certified %s (%s): rule_ids=%s", problem_id, entry.coverage, signature.rule_ids)

    if cache.null_uim is None or cache.null_offered_requests is None:
        # An older cache stored the integral and not the request count. Measuring again is what
        # puts offered_requests into the new reference.
        null_uim, offered_requests = _measure_null_reference(config, make_environment, release, out_dir)
        cache.put_null_reference(null_uim, offered_requests)
    else:
        null_uim, offered_requests = cache.null_uim, cache.null_offered_requests
    write_references(release_dir, config.seed, null_uim, offered_requests)
    logger.info(
        "wrote references for seed %d: null=%.3f offered_requests=%.3f oracle=0.0",
        config.seed,
        null_uim,
        offered_requests,
    )


# --- The coverage invariant ---------------------------------------------


def _check_problem(
    problem_id: str,
    signature: AlertSignature,
    known: dict[str, AlertSignature],
    library: dict[str, LibraryProblem],
) -> None:
    """Check one measured signature against its declaration and against every signature so far."""
    coverage = library[problem_id].coverage

    if coverage == DECLARED_SILENT and signature.rule_ids:
        raise CoverageError(
            f"{problem_id} is declared alert_silent but fired {list(signature.rule_ids)}; "
            "a fault that fires is not silent — either drop the declaration, or, if no label shape "
            "separates it from a sibling, declare shared_signature_with"
        )
    if coverage != DECLARED_SILENT and not signature.rule_ids:
        raise CoverageError(
            f"{problem_id} fired no pack alert and is not declared alert_silent; "
            "author a covering alert or set alert_silent: true with a reason"
        )

    for other_id, other in known.items():
        _check_pair(problem_id, signature, other_id, other, library)


def _check_pair(
    left_id: str,
    left: AlertSignature,
    right_id: str,
    right: AlertSignature,
    library: dict[str, LibraryProblem],
) -> None:
    """Refuse a pair whose signatures collide unless both problems declare the other."""
    if not (left.claims_everything(right) or right.claims_everything(left)):
        return
    for problem_id, sibling_id in ((left_id, right_id), (right_id, left_id)):
        entry = library.get(problem_id)
        if entry is None or sibling_id not in entry.shared_signature_with:
            raise CoverageError(
                f"{left_id} and {right_id} certified to signatures neither can be told apart from: "
                f"{_shape(left)} and {_shape(right)}. {problem_id} does not declare "
                f"shared_signature_with: [{sibling_id}]. Author a distinctive alert, or declare the "
                "collision on both problems"
            )


def _check_declared_collisions(
    measured: dict[str, AlertSignature],
    known: dict[str, AlertSignature],
    library: dict[str, LibraryProblem],
) -> None:
    """A shared-signature declaration must be true: the problem really does collide with a sibling."""
    for problem_id, signature in measured.items():
        entry = library[problem_id]
        if entry.coverage != SHARED_SIGNATURE:
            continue
        collides = [
            sibling
            for sibling in entry.shared_signature_with
            if sibling in known
            and (signature.claims_everything(known[sibling]) or known[sibling].claims_everything(signature))
        ]
        if not collides:
            raise CoverageError(
                f"{problem_id} declares shared_signature_with {list(entry.shared_signature_with)}, "
                f"but its signature {_shape(signature)} is distinguishable from all of them; "
                "drop the declaration"
            )


def _shape(signature: AlertSignature) -> str:
    """A signature's match predicate, as one line an error message can carry."""
    return json.dumps({rule: signature.labels_for(rule) for rule in signature.rule_ids}, sort_keys=True)


# --- Measurement -------------------------------------------------------------------------------


def _measurement_key(config: EpisodeConfig) -> dict:
    """What a persisted measurement was measured for."""
    return {"run_id": config.run_id, "release_id": config.release_id, "seed": config.seed}


class _MeasurementCache:
    """What this schedule has already cost the cluster, persisted so a refusal resumes."""

    def __init__(self, path: Path, config: EpisodeConfig, *, enabled: bool) -> None:
        self._path = path
        self._enabled = enabled
        self._key = _measurement_key(config)
        self._signatures: dict[str, AlertSignature] = {}
        self.null_uim: float | None = None
        self.null_offered_requests: float | None = None
        if enabled and path.is_file():
            self._load()

    def _load(self) -> None:
        payload = json.loads(self._path.read_text(encoding="utf-8"))
        if payload.get("schedule") != self._key:
            logger.info("%s was measured for another schedule; ignoring it", self._path)
            return
        self._signatures = {
            problem_id: AlertSignature.model_validate(raw) for problem_id, raw in payload["signatures"].items()
        }
        self.null_uim = payload.get("null_uim")
        self.null_offered_requests = payload.get("null_offered_requests")

    def get(self, problem_id: str) -> AlertSignature | None:
        return self._signatures.get(problem_id)

    def put(self, problem_id: str, signature: AlertSignature) -> None:
        self._signatures[problem_id] = signature
        self._flush()

    def put_null_reference(self, null_uim: float, offered_requests: float) -> None:
        self.null_uim = null_uim
        self.null_offered_requests = offered_requests
        self._flush()

    def _flush(self) -> None:
        if not self._enabled:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schedule": self._key,
            "signatures": {pid: sig.model_dump() for pid, sig in self._signatures.items()},
            "null_uim": self.null_uim,
            "null_offered_requests": self.null_offered_requests,
        }
        self._path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _baseline_alert_keys(environment: Environment, samples: int, interval_s: float) -> set[tuple[str, str, str]]:
    """(rule, target, namespace) triples firing with no fault present — baseline noise kept out."""
    keys: set[tuple[str, str, str]] = set()
    for sample in range(max(1, samples)):
        for alert in environment.prometheus.alerts():
            if alert.get("state") == "firing":
                labels = alert.get("labels", {})
                keys.add((labels.get("alertname", ""), labels.get("target", ""), _namespace(labels)))
        if sample < samples - 1:
            time.sleep(interval_s)
    return keys


def _foreign(namespace: str, app: str) -> bool:
    """An alert from another application's namespace, which this problem cannot have caused."""
    try:
        return inventory(namespace).app != app
    except ValueError:
        return False


def _namespace(labels: dict) -> str:
    """The alert's namespace, whichever of the two labels carries it."""
    for key in NAMESPACE_LABEL_KEYS:
        value = labels.get(key)
        if value:
            return value
    return ""


def _measure_signature(
    config: EpisodeConfig,
    scheduled: ScheduledProblem,
    make_environment: Callable[[EpisodeConfig], Environment],
    release: Release,
    out_dir: Path,
    cert_ticks: int,
    baseline: set[tuple[str, str, str]],
) -> AlertSignature:
    """Inject one problem alone, no agent, and read the alerts it added into a signature."""
    solo = replace(
        config,
        run_id=f"cert-{scheduled.spec.problem_id}",
        ticks=cert_ticks,
        problem=scheduled.spec,
        problems=(replace(scheduled, onset_s=0.0, duration_s=None),),
    )
    bundle_path = run_continuous_episode(solo, make_environment(solo), out_dir, release=release, with_agent=False)
    bundle = load_bundle(bundle_path, verify_seal=True)
    t0_s = bundle.ledger[0].t0_s if bundle.ledger else 0.0
    app = inventory(scheduled.namespace).app
    fired = [
        alert
        for alert in bundle.alerts
        if alert.source == "pack"
        and (alert.rule_id, alert.labels.get("target", ""), _namespace(alert.labels)) not in baseline
        and not _foreign(_namespace(alert.labels), app)
    ]
    offsets = [alert.fired_at_s - t0_s for alert in fired]
    return AlertSignature(
        rule_ids=tuple(sorted({alert.rule_id for alert in fired})),
        rule_label_shapes=_rule_label_shapes(fired),
        window_start_s=0.0,
        window_end_s=(max(offsets) + WINDOW_MARGIN_S) if offsets else WINDOW_MARGIN_S,
    )


def _rule_label_shapes(alerts: list) -> dict[str, dict[str, str]]:
    """One label shape per rule."""
    by_rule: dict[str, list] = {}
    for alert in alerts:
        by_rule.setdefault(alert.rule_id, []).append(alert)
    return {rule: _common_labels(group) for rule, group in sorted(by_rule.items())}


def _common_labels(alerts: list) -> dict[str, str]:
    """The discriminative labels every one of these alerts agrees on."""
    shape: dict[str, str] = {}
    for key in SIGNATURE_LABEL_KEYS:
        values = {alert.labels.get(key) for alert in alerts}
        if len(values) == 1 and None not in values:
            shape[key] = alerts[0].labels[key]
    return shape


def _measure_null_reference(
    config: EpisodeConfig,
    make_environment: Callable[[EpisodeConfig], Environment],
    release: Release,
    out_dir: Path,
) -> tuple[float, float]:
    """Run the whole schedule with no agent and return its user impact and offered requests."""
    null = replace(config, run_id=f"{config.run_id}-null")
    bundle_path = run_continuous_episode(null, make_environment(null), out_dir, release=release, with_agent=False)
    bundle = load_bundle(bundle_path, verify_seal=True)
    measured = degradation.compute(bundle, release)
    return measured.uim, measured.offered_requests


# --- Reading and writing a release directory ---------------------------------------------------


def _release_signatures(release_dir: Path, *, exclude: set[str]) -> dict[str, AlertSignature]:
    """Signatures already certified in this release, minus the ones about to be re-measured."""
    problems = release_dir / "problems"
    if not problems.is_dir():
        return {}
    signatures = {}
    for path in sorted(problems.glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        problem_id = payload["problem_id"]
        if problem_id not in exclude:
            signatures[problem_id] = AlertSignature.model_validate(payload["signature"])
    return signatures


def _certified_signature(signature: AlertSignature, entry: LibraryProblem) -> AlertSignature:
    """What gets written: a declared-silent problem records the empty signature it declares."""
    if entry.coverage != DECLARED_SILENT:
        return signature
    return AlertSignature(rule_ids=(), window_start_s=0.0, window_end_s=signature.window_end_s)


def _write_certification(release_dir: Path, problem_id: str, signature: AlertSignature, entry: LibraryProblem) -> None:
    problems = release_dir / "problems"
    problems.mkdir(parents=True, exist_ok=True)
    payload = {
        "problem_id": problem_id,
        "signature": signature.model_dump(),
        "artifact": entry.artifact.model_dump(exclude_defaults=True),
        "coverage": entry.coverage,
    }
    if entry.shared_signature_with:
        payload["shares_signature_with"] = list(entry.shared_signature_with)
    (problems / f"{problem_id}.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description="Certify a continuous schedule against the live build.")
    parser.add_argument("--config", required=True, help="the scored schedule to certify")
    parser.add_argument("--release-dir", required=True, help="the release directory to write into")
    parser.add_argument("--library", default=DEFAULT_LIBRARY, help="the oracle library")
    parser.add_argument("--out", default="runs/cert", help="where the certification bundles are written")
    parser.add_argument("--cert-ticks", type=int, default=3, help="ticks to hold each solo fault for")
    parser.add_argument(
        "--force-recertify",
        action="store_true",
        help="overwrite an existing certification; never use it on a release a run has been scored under",
    )
    parser.add_argument(
        "--fresh",
        action="store_true",
        help="re-inject every problem instead of reusing the measurements a previous run persisted",
    )
    args = parser.parse_args(argv)

    try:
        config = load_episode_config(args.config)
        release_dir = Path(args.release_dir)
        check_release_is_unwritten(release_dir, force=args.force_recertify)
        release = load_release(release_dir, expected_id=config.release_id)
        certify(
            config,
            live_environment,
            release,
            release_dir,
            args.library,
            out_dir=Path(args.out),
            cert_ticks=args.cert_ticks,
            resume=not args.fresh,
        )
    except (HarnessError, ScoringError) as exc:
        # These refusals are by design — a coverage violation, a frozen release, a failed injection.
        print(f"certify: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
