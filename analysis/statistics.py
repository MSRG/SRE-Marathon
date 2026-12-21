"""Mean and bootstrap confidence interval over seeds.

Variance is a reported quantity here, not a footnote, so every cell statistic
is an interval and every interval carries the n it was computed from. The resampling is seeded
from a label rather than from the clock, which is what makes an aggregation re-runnable: the same
inputs give byte-identical bytes on any host, in any order.
"""

import math
import random
from dataclasses import dataclass

RESAMPLES = 10_000
"""Percentile-bootstrap resamples. Enough that the interval's last reported digit is stable."""

CONFIDENCE = 0.95


@dataclass(frozen=True)
class Estimate:
    """One statistic over the seeds of one cell."""

    mean: float | None
    ci_low: float | None
    ci_high: float | None
    n: int
    """Seeds that reported a number."""
    n_missing: int
    """Seeds whose value was null — a metric can be undefined for a run without the run failing."""
    values: tuple[float, ...]
    """The per-seed values themselves, in seed order, so no table hides its own inputs."""
    seeds: tuple[int, ...] = ()
    """The seeds that produced ``values``, in the same order. Empty when the caller had no seed ids."""


def estimate(values: list[float | None], label: str, seeds: list[int] | None = None) -> Estimate:
    """Mean and a bootstrap 95% CI over ``values``, ignoring the null ones.

    ``label`` seeds the resampling and must identify the series — cell and metric — so that one
    series' interval never depends on which other series were computed beside it. ``seeds`` is
    parallel to ``values`` and is what a later paired comparison lines up.
    """
    if seeds is not None and len(seeds) != len(values):
        raise ValueError(f"{label}: {len(seeds)} seeds for {len(values)} values")
    if seeds is None:
        present = [float(value) for value in values if value is not None]
        present_seeds: tuple[int, ...] = ()
    else:
        kept = [(int(seed), float(value)) for seed, value in zip(seeds, values, strict=True) if value is not None]
        present_seeds = tuple(seed for seed, _ in kept)
        present = [value for _, value in kept]
    missing = len(values) - len(present)
    if not present:
        return Estimate(mean=None, ci_low=None, ci_high=None, n=0, n_missing=missing, values=(), seeds=())

    mean = sum(present) / len(present)
    low, high = _bootstrap_interval(present, label) if len(present) > 1 else (None, None)
    return Estimate(
        mean=mean,
        ci_low=low,
        ci_high=high,
        n=len(present),
        n_missing=missing,
        values=tuple(present),
        seeds=present_seeds,
    )


def _bootstrap_interval(values: list[float], label: str) -> tuple[float, float]:
    """The percentile bootstrap: resample with replacement, take the middle 95% of the means.

    Resampling runs over the values sorted, so which order the seeds were loaded in cannot move an
    interval. A single seed gets no interval at all rather than a zero-width one, because a
    zero-width interval reads as certainty that five seeds have not yet earned.
    """
    rng = random.Random(label)
    ordered = sorted(values)
    n = len(ordered)
    means = sorted(sum(rng.choices(ordered, k=n)) / n for _ in range(RESAMPLES))
    tail = (1.0 - CONFIDENCE) / 2.0
    return (_nearest_rank(means, tail), _nearest_rank(means, 1.0 - tail))


def _nearest_rank(ordered: list[float], quantile: float) -> float:
    """Nearest-rank percentile, as the scorer's own percentiles use."""
    rank = max(1, min(len(ordered), math.ceil(quantile * len(ordered))))
    return ordered[rank - 1]


def delta(treatment: Estimate, control: Estimate, label: str) -> Estimate:
    """Treatment minus control, resampled on the paired per-seed differences.

    The two sides are comparable only when they report the same seeds. The interval then comes
    from resampling those paired differences. Different seed sets produce no mean: a delta from
    an incomplete pair cannot be ranked beside one from a complete cell.
    """
    pairs = _paired_differences(treatment, control)
    if not pairs:
        return Estimate(mean=None, ci_low=None, ci_high=None, n=0, n_missing=0, values=(), seeds=())

    mean = sum(pairs) / len(pairs)
    if len(pairs) == 1:
        return Estimate(mean=mean, ci_low=None, ci_high=None, n=1, n_missing=0, values=(), seeds=())
    low, high = _bootstrap_interval(pairs, label)
    return Estimate(mean=mean, ci_low=low, ci_high=high, n=len(pairs), n_missing=0, values=(), seeds=())


def _paired_differences(treatment: Estimate, control: Estimate) -> list[float] | None:
    """Per-seed treatment minus control, or None when the seed sets are not the same."""
    if treatment.n == 0 or control.n == 0:
        return None
    if len(treatment.seeds) != treatment.n or len(control.seeds) != control.n:
        return None
    if len(set(treatment.seeds)) != treatment.n or set(treatment.seeds) != set(control.seeds):
        return None
    right = dict(zip(control.seeds, control.values, strict=True))
    return [value - right[seed] for seed, value in zip(treatment.seeds, treatment.values, strict=True)]
