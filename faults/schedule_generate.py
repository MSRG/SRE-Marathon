"""Sample a Director schedule from an application's runtime cards using category weights.

Docs: faults/README.md

By default each row lands on a random site among the card's declared `sites`
(z-a / z-b / both). Cards that only list `both` always bind to both.

Example:

  uv run python -m faults.schedule_generate --n 6 --seed 7 --site any \\
    --out runs/schedules/seed7.yaml
"""

from __future__ import annotations

import argparse
import random
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

from faults.app_inventory import site_bindings
from faults.cards import FaultCard, cards_by_category, load_cards
from faults.catalog import SINGLE_LEG_FAULT_KEYS
from faults.policy import DEFAULT_AUTO_RECOVER_S
from faults.taxonomy_weights import CATEGORY_WEIGHTS, SITE_CHOICES, renormalize


def _pick_category(rng: random.Random, weights: dict[str, float]) -> str:
    categories = list(weights)
    return rng.choices(categories, weights=[weights[f] for f in categories], k=1)[0]


def _allowed_sites(card: FaultCard, site_mode: str) -> tuple[str, ...]:
    """Intersect card affinity with the run-level site mode."""
    sites = tuple(site for site in card.sites if site != "both" or card.fault_key not in SINGLE_LEG_FAULT_KEYS)
    if site_mode == "any":
        return sites
    if site_mode not in SITE_CHOICES:
        raise ValueError(f"unknown site mode {site_mode!r}")
    if site_mode in sites:
        return (site_mode,)
    return ()


def _pick_card(rng: random.Random, cards: list[FaultCard]) -> FaultCard:
    """Pick a card after the category has already been drawn from taxonomy weights.

    Only `code-bug` coin-flips patch vs other injectors (27% × ½ → 13.5% of the run).
    Other categories, including configuration patches, stay uniform inside the category.
    """
    if not cards:
        raise RuntimeError("empty category pool")
    if cards[0].category != "code-bug":
        return rng.choice(cards)
    patches = [card for card in cards if card.is_code_patch]
    others = [card for card in cards if not card.is_code_patch]
    if patches and others:
        pool = patches if rng.random() < 0.5 else others
        return rng.choice(pool)
    return rng.choice(cards)


def _make_binding(site: str, targets: tuple[str, ...], card: FaultCard, namespaces: dict[str, str]) -> dict[str, Any]:
    if site == "both":
        binding: dict[str, Any] = {
            "site": "both",
            "namespaces": [namespaces["z-a"], namespaces["z-b"]],
        }
        # preserve cross-zone hints from the card when present
        card_binding = card.raw.get("binding")
        if isinstance(card_binding, dict):
            for key in ("source_zone", "target_zone"):
                if key in card_binding:
                    binding[key] = card_binding[key]
    else:
        binding = {"site": site, "namespace": namespaces[site]}
    if targets:
        binding["targets"] = list(targets)
    return binding


def _application(cards: list[FaultCard]) -> str:
    applications = {card.app for card in cards}
    if len(applications) != 1:
        raise ValueError("a schedule must use one application's card pool")
    return applications.pop()


def generate_schedule(
    cards: list[FaultCard],
    *,
    n: int,
    seed: int,
    site: str,
    horizon_s: float,
    duration_s: float,
    compression: float,
    include_patches: bool = True,
    app: str | None = None,
) -> dict[str, Any]:
    if n < 1:
        raise ValueError("n must be >= 1")
    inferred = _application(cards)
    if app is not None and app != inferred:
        raise ValueError(f"{app} was selected, but the cards belong to {inferred}")
    app = inferred
    namespaces = site_bindings(app)
    available = set(namespaces) | ({"both"} if {"z-a", "z-b"} <= namespaces.keys() else set())
    if site != "any" and site not in available:
        raise ValueError(f"{app}: site {site!r} is not configured")

    def allowed(card: FaultCard) -> tuple[str, ...]:
        return tuple(choice for choice in _allowed_sites(card, site) if choice in available)

    eligible = [card for card in cards if card.schedulable and allowed(card)]
    if not include_patches:
        eligible = [card for card in eligible if not card.is_code_patch]
    by_category = {category: items for category, items in cards_by_category(eligible).items() if items}
    weights = renormalize(CATEGORY_WEIGHTS, set(by_category))
    rng = random.Random(seed)

    entries: list[dict[str, Any]] = []
    category_hits: Counter[str] = Counter()
    site_hits: Counter[str] = Counter()
    onsets = sorted(rng.uniform(0, max(horizon_s * 0.8, 1.0)) for _ in range(n))

    for index, onset in enumerate(onsets):
        category = _pick_category(rng, weights)
        card = _pick_card(rng, by_category[category])
        choices = allowed(card)
        if not choices:
            raise RuntimeError(f"card {card.problem_id} has no sites under mode {site!r}")
        chosen_site = rng.choice(choices)
        category_hits[category] += 1
        site_hits[chosen_site] += 1
        entries.append(
            {
                "problem_id": card.problem_id,
                "fault_key": card.fault_key,
                "category": card.category,
                "onset_s": round(onset, 3),
                "duration_s": duration_s,
                "overlap_intent": "independent",
                "binding": _make_binding(chosen_site, card.targets, card, namespaces),
            }
        )
        # stable unique ids when the same card is sampled twice
        if sum(1 for e in entries if e["problem_id"] == card.problem_id) > 1:
            entries[-1]["problem_id"] = f"{card.problem_id}#{index}"

    empty_categories = sorted(category for category in CATEGORY_WEIGHTS if category not in by_category)
    return {
        "app": app,
        "compression": compression,
        "horizon_s": horizon_s,
        "seed": seed,
        "site_mode": site,
        "category_weights_target": dict(CATEGORY_WEIGHTS),
        "category_weights_used": weights,
        "categories_without_schedulable_cards": empty_categories,
        "include_patches": include_patches,
        "patch_sample_count": sum(1 for e in entries if str(e["fault_key"]).startswith("patch.")),
        "category_sample_counts": dict(category_hits),
        "site_sample_counts": dict(site_hits),
        "schedule": entries,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--n", type=int, default=6, help="number of schedule rows")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument(
        "--site",
        choices=("any", *SITE_CHOICES),
        default="any",
        help="any = random among each card's sites; z-a/z-b/both = constrain to that binding",
    )
    parser.add_argument("--horizon-s", type=float, default=3600.0)
    parser.add_argument("--duration-s", type=float, default=float(DEFAULT_AUTO_RECOVER_S))
    parser.add_argument("--compression", type=float, default=1.0)
    parser.add_argument("--cards-dir", type=Path, default=None)
    parser.add_argument("--app", choices=("as", "ob", "tt"), help="select the application's card pool and bindings")
    parser.add_argument(
        "--no-patches",
        action="store_true",
        help="exclude code-patch cards (UPD-* image rollouts) from sampling",
    )
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    apps = {"as": "astronomy-shop", "ob": "online-boutique", "tt": "train-ticket"}
    cards_dir = args.cards_dir
    if cards_dir is None and args.app:
        cards_dir = Path(__file__).resolve().parent / f"cards-{args.app}"
    doc = generate_schedule(
        load_cards(cards_dir),
        n=args.n,
        seed=args.seed,
        site=args.site,
        horizon_s=args.horizon_s,
        duration_s=args.duration_s,
        compression=args.compression,
        include_patches=not args.no_patches,
        app=apps.get(args.app),
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    print(f"wrote {args.out} ({len(doc['schedule'])} entries)")
    print(f"sample counts: {doc['category_sample_counts']}")
    print(f"site counts: {doc['site_sample_counts']}")
    print(f"code-patch rows: {doc['patch_sample_count']}")
    if doc["categories_without_schedulable_cards"]:
        print(f"empty categories (skipped): {doc['categories_without_schedulable_cards']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
