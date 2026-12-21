"""Load injectable fault cards from the approved hierarchy under faults/cards-as/."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from faults.taxonomy_weights import CATEGORY_WEIGHTS, DEFAULT_CARD_SITES, SITE_CHOICES

CARDS_DIR = Path(__file__).resolve().parent / "cards-as"
CARD_APPLICATIONS = {"cards-as": "astronomy-shop", "cards-ob": "online-boutique", "cards-tt": "train-ticket"}


@dataclass(frozen=True)
class FaultCard:
    problem_id: str
    category: str
    family: str | None
    scope: str
    temporal_class: str
    impact_tier: str
    fault_key: str
    targets: tuple[str, ...]
    sites: tuple[str, ...]
    mechanism: dict[str, Any]
    schedulable: bool
    raw: dict[str, Any]
    app: str = "astronomy-shop"

    @property
    def needs_targets(self) -> bool:
        return bool(self.targets) or self.mechanism.get("arg_source") == "targets"

    @property
    def is_code_patch(self) -> bool:
        return self.mechanism.get("kind") == "code-patch"


def _parse_sites(path: Path, data: dict[str, Any]) -> tuple[str, ...]:
    raw = data.get("sites")
    if raw is None:
        return DEFAULT_CARD_SITES
    sites = tuple(str(s) for s in raw)
    if not sites:
        raise ValueError(f"{path}: sites must be non-empty")
    bad = sorted(set(sites) - set(SITE_CHOICES))
    if bad:
        raise ValueError(f"{path}: unknown sites {bad}; allowed {list(SITE_CHOICES)}")
    # preserve declared order, drop dupes
    seen: set[str] = set()
    ordered: list[str] = []
    for site in sites:
        if site not in seen:
            seen.add(site)
            ordered.append(site)
    return tuple(ordered)


def _parse(path: Path, data: dict[str, Any], app: str = "astronomy-shop") -> FaultCard:
    problem_id = str(data["problem_id"])
    category = str(data["category"])
    if category not in CATEGORY_WEIGHTS:
        raise ValueError(f"{path}: unknown category {category!r}")
    fault_key = str(data.get("fault_key") or problem_id)
    targets = tuple(str(t) for t in data.get("targets") or ())
    return FaultCard(
        problem_id=problem_id,
        category=category,
        family=str(data["family"]) if "family" in data else None,
        scope=str(data["scope"]),
        temporal_class=str(data.get("temporal_class", "immediate")),
        impact_tier=str(data.get("impact_tier", "g1")),
        fault_key=fault_key,
        targets=targets,
        sites=_parse_sites(path, data),
        mechanism=dict(data.get("mechanism") or {}),
        schedulable=bool(data.get("schedulable", True)),
        raw=data,
        app=app,
    )


def _validate_layout(root: Path, path: Path, data: dict[str, Any]) -> None:
    parts = path.relative_to(root).parts
    problem_id = str(data.get("problem_id", ""))
    if path.stem != problem_id:
        raise ValueError(f"{path}: filename stem must equal problem_id {problem_id!r}")

    if parts[0] == "code-patch":
        if len(parts) != 3:
            raise ValueError(f"{path}: code-patch cards require code-patch/<category>/<problem-id>.yaml")
        _, category, _ = parts
        if data.get("category") != category:
            raise ValueError(f"{path}: YAML category must match path category {category!r}")
        if data.get("scope") != "code-patch":
            raise ValueError(f"{path}: code-patch card scope must be 'code-patch'")
        if "family" in data:
            raise ValueError(f"{path}: code-patch cards must not declare family")
        return

    if len(parts) != 4:
        raise ValueError(f"{path}: direct cards require <category>/<family>/<scope>/<problem-id>.yaml")
    category, family, scope, _ = parts
    expected = {"category": category, "family": family, "scope": scope}
    for field, value in expected.items():
        if data.get(field) != value:
            raise ValueError(f"{path}: YAML {field} must match path {field} {value!r}")


def _load(root: Path, path: Path) -> FaultCard:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: card must be a YAML mapping")
    _validate_layout(root, path, data)
    declared = data.get("app")
    app = CARD_APPLICATIONS.get(root.resolve().name, declared or "astronomy-shop")
    if app not in CARD_APPLICATIONS.values() or (declared and declared != app):
        raise ValueError(f"{path}: application does not match the card tree")
    return _parse(path, data, app)


def load_cards(directory: Path | None = None) -> list[FaultCard]:
    root = directory or CARDS_DIR
    paths = sorted(root.rglob("*.yaml"))
    if not paths:
        raise FileNotFoundError(f"no cards under {root}")
    cards = [_load(root, path) for path in paths]
    ids = [c.problem_id for c in cards]
    if len(set(ids)) != len(ids):
        raise ValueError(f"duplicate problem_id in {root}")
    return cards


def cards_by_category(cards: list[FaultCard]) -> dict[str, list[FaultCard]]:
    grouped: dict[str, list[FaultCard]] = {category: [] for category in CATEGORY_WEIGHTS}
    for card in cards:
        grouped[card.category].append(card)
    return grouped
