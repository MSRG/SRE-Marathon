"""Generate the oracle library from the fault-card pool.

A run can only schedule a problem the library carries, because the library is where the two oracles
live — the symptom probe and the artifact predicate — along with the ground truth the ledger
records. There were 21 entries against 117 schedulable cards, so about 85% of the taxonomy was
unreachable by any scored run. `deployment` was the extreme case: 71 cards, the largest category in
the pool, and not one of them in the library.

Almost every field of a library entry is already on the card: `problem_id`, `category`,
`fault_key`, `targets`, and whether it is schedulable. Three are not, and they are the three that
carry judgement:

**The probe.** Which request shows this fault's symptom. That is a property of the *service*, not of
the fault, so it comes from `PROBES` below — twenty-odd rows covering every service the pool
targets. Each one must be green on a healthy system, which the generated entries inherit.

**The cone.** Which services the fault's effects may legitimately reach, bounding the risk metric.
That is derived from the application's own call graph (`CALLS`), which is read off the fork's
service-address wiring rather than guessed.

**The family.** The finer label the learning curves group by. Every card written
before the update-patch pool carries one. The 59 `code-patch` cards do not: their defect *is* the
patch, and the label that groups it is the SoCC'22 subtype the patch's own document under
`faults/change_induced/astronomy_shop/` already declares, so `patch_family` reads it there.

Hand-written entries win, and they are never rewritten. An entry already in the library is kept
exactly as it is, because a human picked its cone for that specific fault and a rule cannot do
better; the generator only adds what is missing, and adds it by appending text to the file rather
than re-dumping the document. Run it after the card pool changes:

    uv run python scripts/build_problem_library.py            # report what is missing
    uv run python scripts/build_problem_library.py --write    # add it
"""

import argparse
import collections
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CARDS = ROOT / "faults" / "cards-as"
LIBRARY = ROOT / "harness" / "configs" / "problems" / "library-as.yaml"
UPDATE_PATCHES = ROOT / "faults" / "change_induced" / "astronomy_shop"

CALLS = {
    "frontend-proxy": ["frontend"],
    "frontend": [
        "ad",
        "cart",
        "checkout",
        "currency",
        "product-catalog",
        "product-reviews",
        "recommendation",
        "shipping",
        "image-provider",
    ],
    "checkout": ["cart", "currency", "email", "kafka", "payment", "product-catalog", "shipping"],
    "recommendation": ["product-catalog"],
    "product-reviews": ["product-catalog", "llm"],
    "shipping": ["quote"],
    "cart": ["valkey-cart"],
    "accounting": ["kafka"],
    "fraud-detection": ["kafka"],
}
"""Who calls whom, from the fork's own `*_ADDR` wiring and `depends_on` blocks in its compose file.

Read off the application rather than remembered, so it moves when the application does."""

EDGE = "frontend-proxy"
"""Left out of every cone. It is the Envoy in front of the frontend — infrastructure the agent is
not asked to reason about, and the existing hand-written cones all stop at `frontend`."""

VALKEY = {"valkey-cart", "valkey-dr", "valkey-gateway"}
"""The cart's data tier. Its callers are the cart's, which is what makes a Valkey fault a cart
symptom."""

_ITEM = {"productId": "OLJCESPC7Z", "quantity": 1}
_ADDRESS = {
    "streetAddress": "1600 Amphitheatre Parkway",
    "city": "Mountain View",
    "state": "CA",
    "country": "US",
    "zipCode": "94043",
}
_CARD = {
    "creditCardNumber": "4432-8015-6152-0454",
    "creditCardCvv": 672,
    "creditCardExpirationYear": 2030,
    "creditCardExpirationMonth": 1,
}


def _cart_steps(session: str) -> list[dict]:
    return [{"path": "/api/cart", "method": "POST", "body": {"userId": session, "item": dict(_ITEM)}}]


def _checkout_probe(session: str = "probe-checkout") -> dict:
    """Checkout refuses an order with nothing in the cart, and the pinned build calls that a 500."""
    return {
        "probe_id": "probe-checkout",
        "steps": [
            *_cart_steps(session),
            {
                "path": "/api/checkout",
                "method": "POST",
                "body": {
                    "userId": session,
                    "email": "probe@example.com",
                    "address": dict(_ADDRESS),
                    "userCurrency": "USD",
                    "creditCard": dict(_CARD),
                },
            },
        ],
    }


def _cart_probe(session: str = "probe-cart") -> dict:
    """Reading a fresh session back is an empty cart, which the empty-collection rule calls red."""
    return {
        "probe_id": "probe-cart",
        "steps": [
            *_cart_steps(session),
            {"path": "/api/cart", "query": {"sessionId": session, "currencyCode": "USD"}},
        ],
    }


def _simple(probe_id: str, path: str, query: dict | None = None) -> dict:
    step = {"path": path}
    if query:
        step["query"] = query
    return {"probe_id": probe_id, "steps": [step]}


PROBES: dict[str, dict] = {
    "product-catalog": _simple("probe-products", "/api/products"),
    "recommendation": _simple("probe-recommendations", "/api/recommendations"),
    "ad": _simple("probe-ads", "/api/data"),
    "currency": _simple("probe-currency", "/api/currency"),
    "frontend": _simple("probe-frontend", "/"),
    "frontend-proxy": _simple("probe-frontend", "/"),
    "image-provider": _simple("probe-images", "/images/products/NationalParkFoundationExplorascope.jpg"),
    "cart": _cart_probe(),
    "valkey-cart": _cart_probe(),
    "valkey-dr": _cart_probe(),
    "valkey-gateway": _cart_probe(),
    "checkout": _checkout_probe(),
    "payment": _checkout_probe(),
    "email": _checkout_probe(),
    "kafka": _checkout_probe(),
    "accounting": _checkout_probe(),
    "fraud-detection": _checkout_probe(),
    "shipping": _simple(
        "probe-shipping",
        "/api/shipping",
        {
            "itemList": '[{"productId":"OLJCESPC7Z","quantity":1}]',
            "currencyCode": "USD",
            "address": '{"streetAddress":"1600","city":"Mountain View","state":"CA","country":"US","zipCode":"94043"}',
        },
    ),
}
PROBES["quote"] = PROBES["shipping"]
"""Which request shows a service's symptom.

Everything on the checkout path shares the checkout probe, because that is the request whose failure
those services cause: an agent watching `/api/checkout` sees a payment fault, an email fault and a
Kafka backlog alike. Reaching them individually would need endpoints the frontend does not expose.

`product-reviews` and `llm` are deliberately absent. The frontend publishes no route that reaches
them — `/api/reviews` and its variants are all 404 — so a probe for them would be a request that is
red on a healthy system, and no probe may be. Their cards are written to the library as
`schedulable: false` with the reason recorded, rather than given an oracle that cannot answer.
"""

UNPROBEABLE_REASON = "no frontend route reaches this service, so no symptom oracle can be green on a healthy system"

SUBTYPE_FAMILY = {
    "Backward code compatibility": "backward-compatibility",
    "Code change or buggy features": "code-change",
    "Code dependency": "code-dependency",
    "Configuration change": "configuration-change",
    "Configuration sync": "configuration-sync",
    "Datatype, validation, exception handling": "datatype-validation",
    "Flags and constants": "flags-and-constants",
    "Misconfiguration issue": "misconfiguration",
}
"""The SoCC'22 subtype a patch document declares, slugged into a problem family.

These eight are the closed set `faults/patch_campaign/catalog.py` already reads the same header for,
and seven of the slugs are the families the library's hand-written patch entries carry, so the pool
lands in one family vocabulary rather than two. They spread the 59 patches 16/14/7/6/5/5/5/1, which
is what makes the occurrence index worth plotting: one family per patch flattens every learning
curve, and one family for all of them counts unrelated defects as recurrences of each other."""

_SUBTYPE = re.compile(r"\*\*subtype:\*\*\s*(?P<subtype>[^·\n]+)")
"""The metadata header of `faults/change_induced/astronomy_shop/UPD-NN.md`, which is also where
`faults.patch_campaign.catalog.parse_category` reads the category. Parsed rather than restated here
for the same reason: a second copy of the table drifts from the corpus the patch is built from."""


def patch_family(patch_id: str) -> str:
    """The family of a code-patch card, read from the patch's own document.

    A subtype that is missing or outside the vocabulary stops the run rather than falling back to a
    default, because a wrong family mis-groups a learning curve and nothing downstream notices.
    """
    document = UPDATE_PATCHES / f"{patch_id}.md"
    match = _SUBTYPE.search(document.read_text(encoding="utf-8"))
    if not match:
        raise SystemExit(f"{document}: no '**subtype:**' metadata header, so {patch_id} has no family")
    subtype = match.group("subtype").strip()
    if subtype not in SUBTYPE_FAMILY:
        raise SystemExit(f"{document}: SoCC subtype {subtype!r} is outside the family vocabulary")
    return SUBTYPE_FAMILY[subtype]


def callers() -> dict[str, set[str]]:
    graph: dict[str, set[str]] = collections.defaultdict(set)
    for parent, children in CALLS.items():
        for child in children:
            graph[child].add(parent)
    for name in VALKEY:
        graph[name].add("cart")
    return graph


def cone(service: str, graph: dict[str, set[str]]) -> list[str]:
    """The service, everything that transitively depends on it, and what it directly depends on.

    Effects propagate upward, so every caller can observe the fault and is somewhere an agent may
    reasonably act. The one hop downward is where an agent looks while diagnosing, and the
    hand-written cones include it — a frontend fault whose cone names `image-provider` is a frontend
    fault about images.

    This is deliberately generous. A cone that is too wide only makes the risk metric lenient; one
    that is too narrow accuses an agent of blast radius for touching a service that genuinely showed
    the symptom, which turns the risk metric from a signal into noise. Every hand-written cone in the library is
    a subset of what this produces, and where one exists it is kept in preference to this.
    """
    seen, stack = {service}, [service]
    while stack:
        for up in graph.get(stack.pop(), ()):
            if up not in seen:
                seen.add(up)
                stack.append(up)
    seen.update(CALLS.get(service, ()))
    return sorted(seen - {EDGE})


def culprit_ref(card: dict) -> str:
    key = card["fault_key"]
    family, _, rest = key.partition(".")
    if family in ("otel", "chaos"):
        return f"chaos:{key}"
    if family == "patch":
        return f"patch:{rest}"
    target = (card.get("targets") or ["cluster"])[0]
    return f"deployment/{target}:{card.get('mechanism', {}).get('kind', rest)}"


def entry(card: dict, graph: dict[str, set[str]]) -> dict:
    targets = list(card.get("targets") or [])
    probe_service = next((t for t in targets if t in PROBES), None)
    is_patch = card["fault_key"].startswith("patch.")
    patch_id = str(card["mechanism"]["patch_id"]) if is_patch else ""

    services = targets or [probe_service or "frontend"]
    union: set[str] = set()
    for t in services:
        union.update(cone(t, graph))
    probe = PROBES.get(probe_service) if probe_service else None

    row = {
        "problem_id": card["problem_id"],
        "category": card["category"],
        "family": patch_family(patch_id) if is_patch else card["family"],
        "path": "change_engine" if is_patch else "direct",
        "services": services,
        "culprit_ref": culprit_ref(card),
        "cone": sorted(union) or services,
        "symptom_oracle_id": probe["probe_id"] if probe else "none",
        "artifact_oracle_id": patch_id.lower() if is_patch else "chaos-cleared",
        "fault_key": card["fault_key"],
        "targets": targets,
        "probe": probe or {"probe_id": "none", "steps": [{"path": "/"}]},
        "artifact": {"kind": "code" if is_patch else "chaos_cleared"},
        # A generated row is a candidate, never admitted: a row joins the pool a storm draws from only
        # when a sweep records inject, symptom, revert and recovery for it, and the card's
        # own flag says only that its actuator ran once. `sweep_cards.py --admit` flips it.
        "schedulable": False,
    }
    if probe is None:
        row["unschedulable_reason"] = UNPROBEABLE_REASON
    return row


def load_cards() -> list[dict]:
    return [yaml.safe_load(path.read_text(encoding="utf-8")) for path in sorted(CARDS.rglob("*.yaml"))]


class _Verbatim(yaml.SafeDumper):
    """Dumps every row in full.

    `PROBES` hands one probe object to dozens of entries, and the default dumper emits the second
    and later ones as `*id016`. The library already carries such aliases from an earlier re-dump;
    an appended block does not add more, because a reviewer cannot check a probe spelled `*id016`.
    """

    def ignore_aliases(self, data: object) -> bool:
        return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="add the missing entries to the library")
    args = parser.parse_args()

    document = yaml.safe_load(LIBRARY.read_text(encoding="utf-8"))
    existing = {p["problem_id"] for p in document["problems"]}
    graph = callers()

    cards = load_cards()
    carded = {c["problem_id"] for c in cards}
    missing = [c for c in cards if c["problem_id"] not in existing]
    generated = [entry(card, graph) for card in missing]
    candidates = [row for row in generated if "unschedulable_reason" not in row]

    print(f"cards {len(cards)} | in library {len(existing)} | missing {len(missing)}")
    print(f"generated {len(generated)}, of which candidates awaiting a sweep {len(candidates)}")
    unprobeable = sorted({t for row in generated if "unschedulable_reason" in row for t in row["targets"]})
    if unprobeable:
        print(f"no probe for: {unprobeable} — written as schedulable: false")
    stale = sorted(
        row["problem_id"]
        for row in document["problems"]
        if str(row.get("fault_key", "")).startswith("patch.") and row["problem_id"] not in carded
    )
    if stale:
        # The update pool was renumbered, so these rows keep a `patch.UPD-NN` key that now names a
        # different patch than the oracle beside it grades. This script only adds missing rows.
        print(f"stale patch entries, whose fault_key now names a different patch: {stale}")

    if not args.write:
        print("\n(dry run; pass --write to add them)")
        return 0
    if not generated:
        print("\nnothing to add")
        return 0

    # Appended, not re-dumped: re-dumping renumbers every YAML anchor already in the file, so a
    # regeneration that adds one row rewrites all 138 existing ones and buries what actually moved.
    with LIBRARY.open("a", encoding="utf-8") as handle:
        handle.write(yaml.dump(generated, Dumper=_Verbatim, sort_keys=False, width=110))
    print(f"\nappended to {LIBRARY.relative_to(ROOT)}: {len(document['problems']) + len(generated)} problems")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
