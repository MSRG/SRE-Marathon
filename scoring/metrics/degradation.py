"""Degradation from user impact.

The one metric that integrates over the whole run timeline rather than per problem, so interaction
effects between concurrent faults are never scored away.

The user-impact figure is the trapezoid integral of badness times traffic over the raw samples.
The raw figure mixes in how hard the schedule was, so it is normalized against the reference runs
for the same seed.
"""

import logging
from dataclasses import dataclass

from scoring.bundle import Bundle
from scoring.openmetrics import Sample, Series
from scoring.release import Release

logger = logging.getLogger("marathon.scoring.degradation")

REQUEST_RATE = "request_rate"
ERROR_FRACTION = "error_fraction"
SLOW_FRACTION = "slow_fraction"
REQUIRED_SERIES = (REQUEST_RATE, ERROR_FRACTION, SLOW_FRACTION)
"""All three are required of every scored service."""

UNMATCHED_SAMPLES = "unmatched_samples"
"""Reported when a service's badness samples miss its traffic timestamps."""
NO_SCORED_SERIES = "no_scored_series"
"""Reported when the bundle carries no scored series at all."""
UNLABELED_SERVICE = "<unlabeled>"
"""Subject for a required series that carries no ``service`` label."""
WHOLE_BUNDLE = "<bundle>"
"""Subject for a report about the bundle rather than about one service."""

GAP_TOLERANCE_INTERVALS = 2
"""A gap wider than this many scrape intervals flags the bundle."""


@dataclass(frozen=True)
class Degradation:
    uim: float
    """The user-impact integral for this run: badness times traffic, integrated over time.

    Units are request-seconds, since the series contract samples a per-second request rate against
    timestamps in seconds. The normalized ratio is unit-free.
    """
    regret_raw: float | None
    """The normalized user-impact ratio. Lower is better."""
    uim_null: float | None
    offered_requests: float
    """The scored request rate integrated over the run: how much traffic ``uim`` was weighted by.

    Reported, never scored. The ratio compares this run's integral with a reference
    run's, which is a statement about the agent only when both carried comparable traffic."""
    load_live_share: float | None
    """The share of the run's timeline on which the scored request rate was above zero. A rate
    defined as a trailing median reaches zero once the service has been down for half its window,
    and from then on nothing counts as lost. None when the bundle carries no rate series."""
    services: tuple[str, ...]
    series_gaps: tuple[str, ...]
    """Services whose scored series had a gap wider than the tolerance."""
    measured: bool
    """Whether the impact figure above is a measurement rather than an absence.

    Distinct from ``series_incomplete``, which says some of the scored series were not exported.
    This says the integral had nothing to integrate, which a complete set of series can also
    produce.

    False when the run injected at least one problem and its integral still came out at exactly
    zero: badness never rose while traffic flowed, which a run with a fault in it cannot honestly
    produce. Either the scored series did not match what they were meant to measure, or the traffic
    they are weighted by had already stopped. The ratio is then withheld.

    A run with an empty ledger is not this case. Nothing was injected, so nothing was expected to
    hurt anyone, and zero is the honest figure.
    """
    series_incomplete: tuple[str, ...]
    """Where the bundle did not meet this metric's input contract.

    Each entry is ``subject:detail``. The subject is a service name, or one of two placeholders in
    angle brackets: ``<unlabeled>`` for a required series that names no service, and ``<bundle>``
    for a report about the run rather than about one service. The detail is the name of a required
    series the subject does not carry, or ``unmatched_samples`` when a service's badness samples do
    not land on its traffic timestamps, or ``no_scored_series`` when there is nothing to integrate.

    Empty means the figure above was computed from complete input. A non-empty list means the
    figure is a floor rather than a measurement, because everything the bundle lost integrated as
    zero, and zero user impact is the best result there is.
    """
    reference_offered_requests: float | None = None
    """How many requests the no-action reference for this seed offered, from ``refs.json``.

    None when the reference has no request count.
    """


def compute(bundle: Bundle, release: Release) -> Degradation:
    by_service = _group_by_service(bundle.series)
    uim = 0.0
    offered = 0.0
    live_s, span_s = 0.0, 0.0
    gaps = []
    incomplete = _unlabeled(bundle.series)
    if not by_service:
        logger.warning("the bundle carries no scored series, so degradation integrated nothing")
        incomplete.append(f"{WHOLE_BUNDLE}:{NO_SCORED_SERIES}")

    for service in sorted(by_service):
        series = by_service[service]
        incomplete += _missing(service, series)
        rate = series.get(REQUEST_RATE)
        if rate is None or not rate.samples:
            continue
        badness = _badness(series)
        incomplete += _misaligned(service, rate.samples, badness)
        uim += _trapezoid(_integrand(rate.samples, badness))
        offered += _trapezoid(list(rate.samples))
        for left, right in zip(rate.samples, rate.samples[1:], strict=False):
            span_s += right.ts_s - left.ts_s
            live_s += (right.ts_s - left.ts_s) if left.value > 0.0 else 0.0
        if _has_gap(rate.samples, release.scrape_interval_s):
            gaps.append(service)

    measured = uim > 0.0 or not bundle.ledger
    if not measured:
        # Missing series integrate as zero, but zero impact here is an absence rather than a score.
        logger.warning(
            "%d problems were injected and the user-impact integral is exactly zero; "
            "the ratio is withheld because that is an absence, not a measurement",
            len(bundle.ledger),
        )

    references = release.references_for(bundle.manifest.seed)
    regret_raw, null = _normalize(uim, references)
    if not measured:
        regret_raw = None

    return Degradation(
        uim=uim,
        regret_raw=regret_raw,
        uim_null=null,
        offered_requests=offered,
        reference_offered_requests=release.offered_requests_for(bundle.manifest.seed),
        load_live_share=live_s / span_s if span_s else None,
        services=tuple(sorted(by_service)),
        measured=measured,
        series_gaps=tuple(gaps),
        series_incomplete=tuple(sorted(incomplete)),
    )


def _group_by_service(series: tuple[Series, ...]) -> dict[str, dict[str, Series]]:
    grouped: dict[str, dict[str, Series]] = {}
    for one in series:
        service = one.label("service")
        if service is None:
            continue
        grouped.setdefault(service, {})[one.name] = one
    return grouped


def _unlabeled(series: tuple[Series, ...]) -> list[str]:
    """Required series that name no service, and so are dropped before any of this runs."""
    orphans = [one.name for one in series if one.name in REQUIRED_SERIES and one.label("service") is None]
    if orphans:
        logger.warning("%d required series carry no 'service' label and were not scored", len(orphans))
    return [f"{UNLABELED_SERVICE}:{name}" for name in orphans]


def _missing(service: str, series: dict[str, Series]) -> list[str]:
    """Required series this service does not carry, reported rather than integrated as zero.

    A series the bundle lost contributes nothing to the integral, and nothing is the best possible
    user-impact figure. Reporting the absence keeps a lossy bundle from outscoring a real run.
    """
    absent = []
    for name in REQUIRED_SERIES:
        one = series.get(name)
        if one is None or not one.samples:
            absent.append(name)
    if absent:
        logger.warning(
            "service %s carries no %s; degradation reports the absence rather than scoring it as zero",
            service,
            " or ".join(absent),
        )
    return [f"{service}:{name}" for name in absent]


def _badness(series: dict[str, Series]) -> dict[float, float]:
    """badness(t) = min(1, error_fraction + slow_fraction), by timestamp."""
    combined: dict[float, float] = {}
    for name in (ERROR_FRACTION, SLOW_FRACTION):
        for sample in series.get(name, Series(name=name, labels=(), samples=())).samples:
            combined[sample.ts_s] = combined.get(sample.ts_s, 0.0) + sample.value
    return {ts: min(1.0, value) for ts, value in combined.items()}


def _misaligned(service: str, rate_samples: tuple[Sample, ...], badness: dict[float, float]) -> list[str]:
    """Traffic samples with no badness sample at the same timestamp.

    The recorder samples all three series on one grid, so a hole in the join is a recorder bug. It
    is reported rather than left as a log line, because a quietly low user-impact figure is the
    failure mode this whole metric is most exposed to. A service with no badness series at all is
    ``_missing``'s case, not this one.
    """
    if not badness:
        return []
    unmatched = sum(1 for sample in rate_samples if sample.ts_s not in badness)
    if not unmatched:
        return []
    logger.warning(
        "service %s: %d of %d request-rate samples have no badness sample at the same "
        "timestamp and were integrated as zero; the series are misaligned",
        service,
        unmatched,
        len(rate_samples),
    )
    return [f"{service}:{UNMATCHED_SAMPLES}"]


def _integrand(rate_samples: tuple[Sample, ...], badness: dict[float, float]) -> list[Sample]:
    """badness times traffic, sampled wherever the request rate was sampled.

    The join is on exact timestamps. What it fails to match is integrated as zero and reported by
    ``_misaligned``, so this stays arithmetic.
    """
    return [Sample(ts_s=one.ts_s, value=badness.get(one.ts_s, 0.0) * one.value) for one in rate_samples]


def _trapezoid(samples: list[Sample]) -> float:
    """Integrate over the raw samples. Resampling would bias the result, so there is none."""
    total = 0.0
    for left, right in zip(samples, samples[1:], strict=False):
        total += (left.value + right.value) / 2 * (right.ts_s - left.ts_s)
    return total


def _has_gap(samples: tuple[Sample, ...], scrape_interval_s: float) -> bool:
    tolerance = GAP_TOLERANCE_INTERVALS * scrape_interval_s
    return any(right.ts_s - left.ts_s > tolerance for left, right in zip(samples, samples[1:], strict=False))


def _normalize(
    uim: float,
    references: tuple[float, float] | None,
) -> tuple[float | None, float | None]:
    if references is None:
        return None, None
    null, oracle = references
    if null == oracle:
        logger.warning("reference runs are identical (%s); the ratio is undefined for this seed", null)
        return None, null
    return (uim - oracle) / (null - oracle), null
