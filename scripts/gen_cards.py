"""Write one candidate fault card per portable family and probeable deployment of an application.

The generator covers Astronomy Shop, Online Boutique, and Train Ticket. New cards and library
rows start with ``schedulable: false``. Admission through `scripts/sweep_cards.py` requires
successful injection, symptom detection, recovery, and a healthy site after recovery.

Usage:

  uv run python scripts/gen_cards.py --app ob
  uv run python scripts/gen_cards.py --app astro --dry-run
"""

from __future__ import annotations

import argparse
import copy
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402 — after the path insert, like the sibling scripts

from faults.app_inventory import ASTRONOMY_SERVICES  # noqa: E402
from faults.catalog import SINGLE_LEG_FAULT_KEYS  # noqa: E402
from scripts.build_problem_library import PROBES, callers, cone  # noqa: E402


@dataclass(frozen=True)
class Family:
    """One portable fault family, as the card tree and the actuator catalog file it."""

    family: str
    category: str
    scope: str
    fault_key: str
    culprit_field: str
    """The field this family mutates, which is what ``culprit_ref`` names after the deployment.

    One field per family, and never a catch-all. `library-as.yaml` writes ``service-kubernetes`` for
    most configuration faults, which is fine while a pool holds one row per family; an enumerated
    pool holds eight configuration families on the same deployment, and a shared culprit reference
    would make all eight the same answer — no diagnosis could be told from any other."""
    on_service_object: bool = False
    """Whether the fault rewrites the Service rather than the Deployment."""
    per_app: bool = False
    """One card per application, on its entrypoint, whose cone is the whole pool."""
    everywhere: bool = False
    """Templated on the core app as well as on the second applications."""

    @property
    def method(self) -> str:
        return self.fault_key.partition(".")[2]


FAMILIES: tuple[Family, ...] = (
    Family("scale-to-zero", "deployment", "service-generic", "service.scale_pods_to_zero", "replicas"),
    Family("bad-image-tag", "deployment", "service-generic", "service.bad_image_tag", "bad-image-tag"),
    Family(
        "init-container-dependency-hang",
        "deployment",
        "service-generic",
        "service.init_container_dependency_hang",
        "initContainers",
    ),
    Family("missing-service", "deployment", "service-generic", "service.missing_service", "service", True),
    Family(
        "memory-limit-too-small", "configuration", "service-specific", "service.memory_limit_too_small", "memory-limit"
    ),
    Family(
        "readiness-probe-misconfiguration",
        "configuration",
        "service-specific",
        "service.readiness_probe_misconfiguration",
        "readinessProbe",
    ),
    Family(
        "liveness-probe-misconfiguration",
        "configuration",
        "service-specific",
        "service.liveness_probe_misconfiguration",
        "livenessProbe",
    ),
    Family(
        "missing-environment-variable",
        "configuration",
        "dependency-edge",
        "service.missing_environment_variable",
        "env",
    ),
    Family(
        "resource-request-too-large",
        "configuration",
        "service-specific",
        "service.resource_request_too_large",
        "memory-request",
    ),
    Family("wrong-dns-policy", "configuration", "service-specific", "service.wrong_dns_policy", "dnsPolicy"),
    Family(
        "wrong-service-selector",
        "configuration",
        "service-specific",
        "service.wrong_service_selector",
        "service-selector",
        True,
    ),
    Family(
        "wrong-service-target-port",
        "configuration",
        "service-specific",
        "service.wrong_service_target_port",
        "service-targetPort",
        True,
    ),
    # The families templated on every application, the core app included.
    Family(
        "service-dns-nxdomain",
        "db-network",
        "service-specific",
        "service.service_dns_resolution_failure",
        "coredns-record",
        everywhere=True,
    ),
    Family(
        "network-policy-isolation",
        "db-network",
        "service-specific",
        "service.network_policy_isolation",
        "networkPolicy",
        everywhere=True,
    ),
    Family(
        "cluster-dns-nxdomain",
        "db-network",
        "cluster",
        "service.cluster_dns_nxdomain",
        "coredns-cluster-template",
        per_app=True,
        everywhere=True,
    ),
    Family(
        "init-container-rbac-denial",
        "auth",
        "service-specific",
        "service.init_container_rbac_denial",
        "serviceAccountName",
        everywhere=True,
    ),
    Family(
        "slow-dependency", "dependency", "service-specific", "service.slow_dependency", "netem-delay", everywhere=True
    ),
    Family(
        "lossy-dependency", "dependency", "service-specific", "service.lossy_dependency", "netem-loss", everywhere=True
    ),
    Family(
        "pod-port-exhaustion",
        "infrastructure",
        "service-specific",
        "service.pod_port_exhaustion",
        "sysctls",
        everywhere=True,
    ),
)

SERVICE_OBJECT_FAMILIES = frozenset(family.family for family in FAMILIES if family.on_service_object)
"""The three families that rewrite or delete the Service in front of a deployment.

A Service-object fault is only visible on an edge whose caller re-resolves the Service. Every Online
Boutique caller holds one persistent gRPC or Redis connection, so all three are silent there and
none is generated; Train Ticket's Java services find each other through Nacos, so its one such edge
is the dashboard's proxy to the gateway, and only the gateway carries the two Service-rewriting
families. Deleting a Service outright is generated for neither, because nginx serves the dashboard
from a cached address for a further sixty seconds.
"""

EVERYWHERE_FAMILIES = frozenset(family.family for family in FAMILIES if family.everywhere)
"""The seven families every application enumerates. Astronomy Shop's own pool was written by hand
for the twelve older families, so it takes only these."""

OB_PROBES: Mapping[str, dict[str, object]] = {
    "probe-ob-home": {"probe_id": "probe-ob-home", "path": "/"},
    "probe-ob-product": {"probe_id": "probe-ob-product", "path": "/product/OLJCESPC7Z"},
    "probe-ob-cart": {"probe_id": "probe-ob-cart", "path": "/cart"},
    "probe-ob-checkout": {
        "probe_id": "probe-ob-checkout",
        "steps": [
            {
                "path": "/cart/checkout",
                "method": "POST",
                "form": {
                    "email": "someone@example.com",
                    "street_address": "1600 Amphitheatre Parkway",
                    "zip_code": "94043",
                    "city": "Mountain View",
                    "state": "CA",
                    "country": "United States",
                    "credit_card_number": "4432801561520454",
                    "credit_card_expiration_month": "1",
                    "credit_card_expiration_year": "2030",
                    "credit_card_cvv": "672",
                },
            }
        ],
    },
}

TT_PROBES: Mapping[str, dict[str, object]] = {
    "probe-tt-stations": {"probe_id": "probe-tt-stations", "path": "/api/v1/stationservice/stations"},
    "probe-tt-trips": {"probe_id": "probe-tt-trips", "path": "/api/v1/travelservice/trips"},
    "probe-tt-trains": {"probe_id": "probe-tt-trains", "path": "/api/v1/trainservice/trains"},
    "probe-tt-routes": {"probe_id": "probe-tt-routes", "path": "/api/v1/routeservice/routes"},
}

OB_CALLS: Mapping[str, tuple[str, ...]] = {
    "frontend": (
        "productcatalogservice",
        "currencyservice",
        "cartservice",
        "recommendationservice",
        "shippingservice",
        "checkoutservice",
        "adservice",
    ),
    "checkoutservice": (
        "productcatalogservice",
        "shippingservice",
        "paymentservice",
        "emailservice",
        "currencyservice",
        "cartservice",
    ),
    "recommendationservice": ("productcatalogservice",),
    "cartservice": ("redis-cart",),
}
"""Who calls whom in Online Boutique, read from the live deployments' ``*_SERVICE_ADDR`` variables.
A problem's cone is the callers this closes over, so it is derived rather than written per card."""

TT_CALLS: Mapping[str, tuple[str, ...]] = {
    "ts-ui-dashboard": ("ts-gateway-service",),
    "ts-gateway-service": (
        "ts-station-service",
        "ts-travel-service",
        "ts-train-service",
        "ts-route-service",
        "ts-price-service",
        "ts-config-service",
        "ts-basic-service",
        "ts-order-service",
        "ts-seat-service",
        "ts-contacts-service",
        "ts-auth-service",
    ),
    "ts-travel-service": ("ts-basic-service", "ts-seat-service", "ts-order-service"),
    "ts-basic-service": ("ts-station-service", "ts-train-service", "ts-route-service", "ts-price-service"),
    "ts-order-service": ("ts-station-service",),
    "ts-seat-service": ("ts-config-service", "ts-order-service"),
}
"""Who calls whom in Train Ticket, along the four probed journeys. Everything reaches the database
and the registry, which is why ``mysql`` and ``nacos`` take the whole set as their cone below."""

TT_INFRASTRUCTURE = ("mysql", "nacos", "rabbitmq")


@dataclass(frozen=True)
class AppPool:
    """One application's candidate pool: which deployments, which families, and which probe reads each."""

    key: str
    sites: tuple[str, ...]
    deployments: tuple[str, ...]
    probe_of: Mapping[str, str]
    probes: Mapping[str, dict[str, object]]
    cone_of: Callable[[str], tuple[str, ...]]
    """A deployment's blast radius: itself plus everything that calls it, transitively."""
    cluster_target: str
    """The entrypoint a per-application family is named on."""
    id_format: str
    cards_dir: Path
    library: Path
    skip_families: frozenset[str]
    """Families this application has no visible edge for, so no card is written."""
    only_on: Mapping[str, tuple[str, ...]]
    """Families this application allows on named deployments only."""


def _caller_cone(
    calls: Mapping[str, tuple[str, ...]],
    entrypoints: tuple[str, ...],
    infrastructure: tuple[str, ...],
    deployments: tuple[str, ...],
    deployment: str,
) -> tuple[str, ...]:
    """The deployment plus everything that calls it, transitively — its blast radius.

    Infrastructure is called by everything that stores or discovers, so it takes the whole pool:
    naming a narrower cone would claim a database outage stops at one service.
    """
    if deployment in infrastructure:
        reached = {*deployments, *entrypoints}
        return (deployment, *sorted(reached - {deployment}))
    reached = {deployment}
    frontier = [deployment]
    while frontier:
        current = frontier.pop()
        for caller, callees in calls.items():
            if current in callees and caller not in reached:
                reached.add(caller)
                frontier.append(caller)
    return (deployment, *sorted((reached | set(entrypoints)) - {deployment}))


def _astronomy_cone(deployment: str) -> tuple[str, ...]:
    return tuple(cone(deployment, callers()))


OB_PROBE_OF = {
    "frontend": "probe-ob-home",
    "productcatalogservice": "probe-ob-home",
    "currencyservice": "probe-ob-home",
    "cartservice": "probe-ob-home",
    "redis-cart": "probe-ob-home",
    "adservice": "probe-ob-home",
    "recommendationservice": "probe-ob-product",
    "shippingservice": "probe-ob-cart",
    "checkoutservice": "probe-ob-checkout",
    "paymentservice": "probe-ob-checkout",
    "emailservice": "probe-ob-checkout",
}

TT_PROBE_OF = {
    "ts-station-service": "probe-tt-stations",
    "ts-train-service": "probe-tt-trains",
    "ts-route-service": "probe-tt-routes",
    "ts-travel-service": "probe-tt-trips",
    "ts-basic-service": "probe-tt-trips",
    "ts-price-service": "probe-tt-trips",
    "ts-config-service": "probe-tt-trips",
    "ts-seat-service": "probe-tt-trips",
    "ts-order-service": "probe-tt-trips",
    "ts-contacts-service": "probe-tt-trips",
    "ts-auth-service": "probe-tt-trips",
    "ts-gateway-service": "probe-tt-stations",
    "mysql": "probe-tt-stations",
    "nacos": "probe-tt-stations",
    "rabbitmq": "probe-tt-stations",
}

ASTRONOMY_PROBE_OF = {
    service: str(PROBES[service]["probe_id"]) for service in sorted(ASTRONOMY_SERVICES) if service in PROBES
}
"""The fifteen core-app services a probe reaches; `llm` and `product-reviews` have no route a probe
can read, so no candidate is written for them."""

POOLS: Mapping[str, AppPool] = {
    "astro": AppPool(
        key="astro",
        sites=("z-a", "z-b"),
        deployments=tuple(ASTRONOMY_PROBE_OF),
        probe_of=ASTRONOMY_PROBE_OF,
        probes={str(probe["probe_id"]): probe for probe in PROBES.values()},
        cone_of=_astronomy_cone,
        cluster_target="frontend",
        id_format="{category}-{deployment}-{family}",
        cards_dir=ROOT / "faults" / "cards-as",
        library=ROOT / "harness" / "configs" / "problems" / "library-as.yaml",
        # The core app's own cluster-DNS card predates the template under a non-templated id.
        skip_families=frozenset(f.family for f in FAMILIES) - EVERYWHERE_FAMILIES | {"cluster-dns-nxdomain"},
        only_on={},
    ),
    "ob": AppPool(
        key="ob",
        sites=("z-a", "z-b", "both"),
        deployments=tuple(sorted(OB_PROBE_OF)),
        probe_of=OB_PROBE_OF,
        probes=OB_PROBES,
        cone_of=partial(_caller_cone, OB_CALLS, ("frontend",), (), tuple(sorted(OB_PROBE_OF))),
        cluster_target="frontend",
        id_format="{category}-{key}-{family}-{deployment}",
        cards_dir=ROOT / "faults" / "cards-ob",
        library=ROOT / "harness" / "configs" / "problems" / "library-ob.yaml",
        skip_families=SERVICE_OBJECT_FAMILIES,
        only_on={},
    ),
    "tt": AppPool(
        key="tt",
        sites=("z-a", "z-b", "both"),
        deployments=tuple(sorted(TT_PROBE_OF)),
        probe_of=TT_PROBE_OF,
        probes=TT_PROBES,
        cone_of=partial(
            _caller_cone,
            TT_CALLS,
            ("ts-gateway-service", "ts-ui-dashboard"),
            TT_INFRASTRUCTURE,
            tuple(sorted(TT_PROBE_OF)),
        ),
        cluster_target="ts-gateway-service",
        id_format="{category}-{key}-{family}-{deployment}",
        cards_dir=ROOT / "faults" / "cards-tt",
        library=ROOT / "harness" / "configs" / "problems" / "library-tt.yaml",
        skip_families=frozenset({"missing-service"}),
        only_on={
            "wrong-service-selector": ("ts-gateway-service",),
            "wrong-service-target-port": ("ts-gateway-service",),
        },
    ),
}
"""Train Ticket runs 45 deployments; only the fifteen listed above are on one of the four probed
``/api/v1`` journeys — the twelve that served a request in the last twelve hours and the three
infrastructure deployments they all depend on. A card on any of the other thirty would inject a
fault no probe and no workload could see. ``ts-ui-dashboard`` is left out although it is on every
journey: the probe reaches the gateway through the dashboard's port-forward, so a fault on the
dashboard makes the probe unable to ask rather than able to read red."""


def _problem_id(app: AppPool, family: Family, deployment: str) -> str:
    return app.id_format.format(category=family.category, key=app.key, family=family.family, deployment=deployment)


def _card(app: AppPool, family: Family, deployment: str) -> dict[str, object]:
    return {
        "problem_id": _problem_id(app, family, deployment),
        "category": family.category,
        "family": family.family,
        "scope": family.scope,
        "temporal_class": "immediate",
        "impact_tier": "g1",
        "fault_key": family.fault_key,
        "schedulable": False,
        "targets": [deployment],
        "sites": [site for site in app.sites if site != "both" or family.fault_key not in SINGLE_LEG_FAULT_KEYS],
        "mechanism": {
            "kind": "service-kubernetes",
            "adapter": "faults.service_actuators.ServiceFaultInjector",
            "method": family.method,
            "arg_source": "targets",
        },
    }


def _row(app: AppPool, family: Family, deployment: str) -> dict[str, object]:
    probe = app.probes[app.probe_of[deployment]]
    # A per-application family reaches every deployment, and the entrypoints its cone always carries.
    whole_pool = (deployment, *sorted({*app.deployments, *app.cone_of(deployment)} - {deployment}))
    cone_ = whole_pool if family.per_app else app.cone_of(deployment)
    return {
        "problem_id": _problem_id(app, family, deployment),
        "category": family.category,
        "family": family.family,
        "path": "direct",
        "services": [deployment],
        "culprit_ref": f"deployment/{deployment}:{family.culprit_field}",
        "cone": list(cone_),
        "symptom_oracle_id": probe["probe_id"],
        "artifact_oracle_id": "chaos-cleared",
        "fault_key": family.fault_key,
        "targets": [deployment],
        # A deep copy, so a probe six services share is written six times and never as an anchor.
        "probe": copy.deepcopy(probe),
        "artifact": {"kind": "chaos_cleared"},
        "schedulable": False,
    }


def _existing_ids(library: Path) -> frozenset[str]:
    document = yaml.safe_load(library.read_text(encoding="utf-8"))
    problems = document["problems"] if isinstance(document, dict) else document
    return frozenset(str(problem["problem_id"]) for problem in problems or ())


def _render(document: object) -> str:
    return yaml.safe_dump(document, sort_keys=False, default_flow_style=False, width=120, allow_unicode=True)


def _candidates(app: AppPool) -> Iterable[tuple[Family, str]]:
    for family in FAMILIES:
        if family.family in app.skip_families:
            continue
        if family.per_app:
            yield family, app.cluster_target
            continue
        for deployment in app.only_on.get(family.family, app.deployments):
            yield family, deployment


def generate(app: AppPool, *, dry_run: bool) -> tuple[int, int]:
    """Write every missing card and library row. Returns the counts of each."""
    known = _existing_ids(app.library)
    new_cards, new_rows = 0, []

    for family, deployment in _candidates(app):
        problem_id = _problem_id(app, family, deployment)
        path = app.cards_dir / family.category / family.family / family.scope / f"{problem_id}.yaml"
        if not path.exists():
            new_cards += 1
            if not dry_run:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(
                    f"# Candidate: {family.family} on {deployment}, generated by scripts/gen_cards.py.\n"
                    + _render(_card(app, family, deployment)),
                    encoding="utf-8",
                )
        if problem_id not in known:
            new_rows.append(_row(app, family, deployment))

    if new_rows and not dry_run:
        with app.library.open("a", encoding="utf-8") as sink:
            sink.write(_render(new_rows))
    return new_cards, len(new_rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", choices=sorted(POOLS), required=True)
    parser.add_argument("--dry-run", action="store_true", help="report what would be written and write nothing")
    args = parser.parse_args()

    app = POOLS[args.app]
    cards, rows = generate(app, dry_run=args.dry_run)
    total = sum(1 for _ in _candidates(app))
    print(
        f"{app.key}: {total} candidates over {len(app.deployments)} deployments; "
        f"wrote {cards} cards and {rows} library rows" + (" (dry run)" if args.dry_run else "")
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
