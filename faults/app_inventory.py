"""Which application a namespace belongs to, and what its service actuators may touch.

The service actuators used to carry the Astronomy Shop's namespaces, service names, image pin and
per-fault target pins as module constants. A second application brings its own of each, so the
actuators read them from here: Astronomy Shop from ``envs/apps/astronomy-shop/sites.json``,
every other application from ``envs/apps/<app>/mirage-<app>.json``.

Which service a fault family may target — the Astronomy pool pins ``memory-limit-too-small`` to
``checkout``, say — is a decision about each card pool rather than a fact the profile records, so
it stays a table here, per application.

A second application declares *portable families* instead of pins. A portable family may target
any deployment the profile makes eligible, and whatever the fault needs to know about that
deployment — which environment variable it reads a dependency's address from, which port its
Service forwards to — is read from the live object when the fault is prepared. That is what turns
one family into one card per deployment rather than one card per application.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path

ENVS_ROOT = Path(__file__).resolve().parents[1] / "envs"
CORE_IMAGE_PIN = ENVS_ROOT / "apps" / "astronomy-shop" / "image-pin.json"
ASTRONOMY = "astronomy-shop"

ASTRONOMY_SERVICES = frozenset(
    {
        "accounting",
        "ad",
        "cart",
        "checkout",
        "currency",
        "email",
        "fraud-detection",
        "frontend",
        "frontend-proxy",
        "image-provider",
        "llm",
        "payment",
        "product-catalog",
        "product-reviews",
        "quote",
        "recommendation",
        "shipping",
    }
)


@dataclass(frozen=True)
class FaultTarget:
    """The one service a fault family may target in an application, and what it needs of it."""

    service: str
    port: int | None = None
    """``wrong-target-port``: the targetPort the Service carries before the fault."""
    env: str | None = None
    """``missing-environment-variable``: the variable the deployment defines."""


ASTRONOMY_TARGETS: Mapping[str, FaultTarget] = {
    "wrong-endpoint-port": FaultTarget("checkout"),
    "missing-environment-variable": FaultTarget("frontend", env="CART_ADDR"),
    "environment-variable-shadowing": FaultTarget("frontend-proxy"),
    "node-selector-unschedulable": FaultTarget("checkout"),
    "pod-anti-affinity-deadlock": FaultTarget("frontend"),
    "rolling-update-strategy-stall": FaultTarget("frontend"),
    "service-port-conflict": FaultTarget("ad"),
    "resource-request-too-large": FaultTarget("recommendation"),
    "memory-limit-too-small": FaultTarget("checkout"),
    "wrong-target-port": FaultTarget("product-catalog", port=8080),
}

PORTABLE_FAMILIES = frozenset(
    {
        "memory-limit-too-small",
        "missing-environment-variable",
        "resource-request-too-large",
        "wrong-target-port",
    }
)
"""The families the core app pins to one service that an application without a pin may aim anywhere.

Every family outside ``ASTRONOMY_TARGETS`` already accepts any eligible service, so it needs no
entry here. The four listed ones are pinned for Astronomy because they were written against one
service's shape; on an application that pins nothing, the shape they need — a resources block, a
dependency-address variable, a Service port — is read from the live object at prepare time, and a
deployment that does not have it refuses the fault rather than being pinned around.

The six remaining pinned families stay Astronomy-only, because each hard-codes something about the
Astronomy Shop that no live read can supply: ``wrong-endpoint-port`` and
``environment-variable-shadowing`` name Astronomy variables, and the four scheduling families
depend on the two-zone node layout the core app builds.
"""


@dataclass(frozen=True)
class AppInventory:
    """One application namespace as the actuators see it."""

    app: str
    namespace: str
    zone: str
    services: frozenset[str]
    image_pin: Path
    image_layout: str
    """How a build pin names an image: ``tag-suffix`` (``repo:tag-service``, the core app's
    build) or ``path`` (``repo/service:tag``, every other build). A pin that lists upstream images
    by full reference (``images``, Train Ticket) declares itself and needs no layout."""
    state_namespace: str | None
    targets: Mapping[str, FaultTarget]

    def pinned(self, family: str) -> FaultTarget | None:
        return self.targets.get(family)

    def eligible(self, family: str) -> bool:
        """Whether ``family`` may target any deployment of this application.

        True for a family the core app never pinned, and for a portable family on an application
        that pins nothing. False for a pinned family, whose one target ``pinned`` names, and for a
        family the core app pinned that no live read can carry to another application.
        """
        if family in self.targets:
            return False
        return family not in ASTRONOMY_TARGETS or family in PORTABLE_FAMILIES


def inventory(namespace: str) -> AppInventory:
    """The application that owns ``namespace``; a namespace no profile claims is unsupported."""
    for entry in _entries():
        if entry.namespace == namespace:
            return entry
    raise ValueError(f"unsupported application namespace {namespace!r}")


def site_bindings(app: str) -> dict[str, str]:
    """Configured zone -> namespace bindings for one application."""
    entries = [entry for entry in _entries() if entry.app == app]
    if not entries:
        raise ValueError(f"unsupported application {app!r}")
    return {entry.zone: entry.namespace for entry in entries}


def deployment_sites(app: str, site: str | None = None) -> tuple[AppInventory, ...]:
    """Select one or both configured sites; omission keeps the configured primary site."""
    if site is None:
        if app == ASTRONOMY:
            return (inventory(site_bindings(app)["z-a"]),)
        metadata = json.loads((ENVS_ROOT / "apps" / app / f"mirage-{app}.json").read_text(encoding="utf-8"))
        return (inventory(metadata["Namespace"]),)
    bindings = site_bindings(app)
    selected = ("z-a", "z-b") if site == "both" else (site,)
    if any(zone not in bindings for zone in selected):
        raise ValueError(f"{app}: sites {selected} are not configured")
    return tuple(inventory(bindings[zone]) for zone in selected)


def _entries() -> tuple[AppInventory, ...]:
    sites = json.loads((ENVS_ROOT / "apps" / "astronomy-shop" / "sites.json").read_text(encoding="utf-8"))["sites"]
    core = tuple(
        AppInventory(
            app=ASTRONOMY,
            namespace=site["active_namespace"],
            zone=site["owner_zone"],
            services=ASTRONOMY_SERVICES,
            image_pin=CORE_IMAGE_PIN,
            image_layout="tag-suffix",
            state_namespace=site["state_namespace"],
            targets=ASTRONOMY_TARGETS,
        )
        for site in sites
    )
    apps = [
        entry
        for profile_path in sorted((ENVS_ROOT / "apps").glob("*/mirage-*.json"))
        if profile_path.parent.name != "astronomy-shop"
        for entry in _profile_entries(profile_path)
    ]
    return (*core, *apps)


def _profile_entries(profile_path: Path) -> tuple[AppInventory, ...]:
    base = _profile_entry(profile_path)
    profile = json.loads(profile_path.read_text(encoding="utf-8"))["Deployment Profile"]
    sites = profile.get("sites", {base.zone: base.namespace})
    if not isinstance(sites, dict) or not sites or set(sites) - {"z-a", "z-b"}:
        raise ValueError(f"{profile_path}: sites must map z-a/z-b to namespaces")
    if any(not isinstance(ns, str) or not ns.strip() for ns in sites.values()):
        raise ValueError(f"{profile_path}: each site requires a namespace")
    if len(set(sites.values())) != len(sites) or sites.get(base.zone) != base.namespace:
        raise ValueError(f"{profile_path}: sites must be distinct and retain the primary namespace")
    return tuple(replace(base, zone=zone, namespace=namespace) for zone, namespace in sites.items())


def _profile_entry(profile_path: Path) -> AppInventory:
    """One second application from its deployment profile; a malformed profile names itself."""
    try:
        raw = json.loads(profile_path.read_text(encoding="utf-8"))
        profile = raw["Deployment Profile"]
        role_map: Mapping[str, list[str]] = profile["role_map"]
        # The workload driver is never a target: killing the traffic an episode is scored on is
        # not a fault, and the core app's hand-written list leaves it out for the same reason.
        drivers = set(role_map.get("workload-driver", []))
        members = [name for role, names in role_map.items() if role != "workload-driver" for name in names]
        return AppInventory(
            app=profile["app"],
            namespace=raw["Namespace"],
            zone=profile["zone"],
            services=frozenset(
                name
                for name in [*profile["services"], *profile.get("infrastructure", []), *members]
                if name not in drivers
            ),
            image_pin=profile_path.parent / "image-pin.json",
            image_layout="path",
            state_namespace=None,
            targets={},
        )
    except (KeyError, TypeError, json.JSONDecodeError) as error:
        raise ValueError(f"{profile_path}: not a deployment profile the actuators can read ({error})") from error
