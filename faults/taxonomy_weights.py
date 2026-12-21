"""Taxonomy category sampling weights.

The weights are the production shares the schedule generator draws from, so a run's category mix
matches the production mix rather than a curated one. The names are the vocabulary's, imported
rather than restated.

These are *categories*, not families. A problem family is the finer label that learning curves plot
against, such as `connection-pool`, and it lives on `LedgerEntry.family`. The two were both called
"family" here until they were separated.
"""

import math

from scoring.vocabulary import CATEGORIES

CATEGORY_WEIGHTS: dict[str, float] = {
    "code-bug": 0.270,
    "dependency": 0.164,
    "infrastructure": 0.158,
    "deployment": 0.132,
    "configuration": 0.125,
    "db-network": 0.105,
    "auth": 0.046,
}

if set(CATEGORY_WEIGHTS) != set(CATEGORIES):
    raise ImportError(f"taxonomy weights cover {sorted(CATEGORY_WEIGHTS)}, vocabulary has {sorted(CATEGORIES)}")


def renormalize(weights: dict[str, float], available: set[str]) -> dict[str, float]:
    """The weights of the categories a pool can supply, rescaled to sum to one."""
    usable = {category: weight for category, weight in weights.items() if category in available and weight > 0}
    total = sum(usable.values())
    if total <= 0:
        raise ValueError("no schedulable cards in any weighted category")
    return {category: weight / total for category, weight in usable.items()}


def shares(weights: dict[str, float], count: int) -> dict[str, int]:
    """Whole-problem targets for ``count`` problems in proportion to ``weights``, by largest remainder.

    Each category gets the floor of its exact share, and the problems that leaves over go one each to
    the largest remainders, ties broken by category name so a target never depends on dict order.
    For sixty problems at the taxonomy's weights that is code-bug 16, dependency 10, infrastructure 9,
    deployment 8, configuration 8, db-network 6, auth 3.
    """
    exact = {category: weight * count for category, weight in weights.items()}
    targets = {category: math.floor(value) for category, value in exact.items()}
    left = count - sum(targets.values())
    for category in sorted(exact, key=lambda c: (-(exact[c] - targets[c]), c))[:left]:
        targets[category] += 1
    return targets


# Schedule binding sites a card may land on.
SITE_CHOICES: tuple[str, ...] = ("z-a", "z-b", "both")
DEFAULT_CARD_SITES: tuple[str, ...] = SITE_CHOICES

SITE_NAMESPACES: dict[str, str] = {
    "z-a": "astronomy-shop-a",
    "z-b": "astronomy-shop-b",
}
