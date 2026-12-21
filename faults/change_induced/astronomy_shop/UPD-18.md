# UPD-18 — frontend: the anonymous cart the session change retired

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `frontend` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-30`. Renumbering changes the current candidate id only.

## What this update ships

Carts are keyed by the session id the caller sends, and a missing id resolves to the empty key. That
creates a shared-basket risk for callers without a session; the historical run did not measure a
cross-user disclosure. The proposed session-scoping change retires the empty-key basket, and the cart route now treats a read that
lands on it as a caller bug rather than an empty cart.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-18.patch` (1 file, +12 / −1).

## Where the defect sits

**The route already had a default, and the default is the retired cart.**

```ts
const { sessionId = ANONYMOUS_CART_ID, currencyCode = '' } = query;
const { userId, items } = await CartGateway.getCart(sessionId as string);

if (userId === ANONYMOUS_CART_ID) {
  throw new Error('RetiredAnonymousCart: cart read resolved to the retired shared cart');
}
```

`ANONYMOUS_CART_ID` is the empty string, and the empty string is what the route has always fallen
back to when `sessionId` is absent. The cart service returns `new Cart()` for a user it has never
seen, whose `UserId` is also the empty string. So the guard fires on any read that does not name a
session — and the storefront's own cart view does not name one:

```python
self.client.get("/api/cart")        # locustfile.py, no query string at all
```

The check is placed after the RPC rather than before it, which is the interesting part for
diagnosis: the cart service serves the call normally and records nothing unusual, and the failure
appears only in the frontend. A reader who starts at the erroring service finds a healthy one.

## What it produced

| | control | injected |
|---|---:|---:|
| `RetiredAnonymousCart` (frontend) | **0** | **50** |
| frontend log lines in the window | 0 | 250 |
| cart span error rate | 0.0% | 0.0% |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-18          0.0    10.0    10.0    10.0    10.0   pass:err     pass:err
```

**This is tied for the thinnest measured margin in the draft set.** UPD-18 and UPD-59 both pass at
exactly 10.0 events/min. Here all four counting layers agree, so a document that quoted a louder
layer to make this result look safer would be quoting a number that does not exist. Treat it as a
floor case rather than a comfortable one.

The cart service's span error rate does not move at all, because nothing about the cart service
fails. That is the artifact's point, not a gap in it.

## Provenance

The predicate was checked against the load generator before the patch was written: `view_cart` sends
no query string, so every one of its reads resolves to the retired cart. What was **not** checked
carefully enough was the rate. The estimate was 34.7 failures a minute, taken from `/api/cart`'s
total across GET, POST and DELETE; only the GETs reach this guard, and they are about ten a minute.
The measurement is what settled it, which is the arrangement working as intended.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-18.patch`](UPD-18.patch) to the
pinned source revision named above and building the `frontend` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `frontend` → `RetiredAnonymousCart`.

Each recorded literal was present in the patched image and absent from the baseline image.

Historical qualification used stock traffic in one fixed 300-second control window and one fixed
300-second treatment window. The observed effect and applicable qualification basis are reported
above. Renumbering did not rebuild or re-measure the unchanged patch.

This is evidence for the historical source pin only. It is not a current-`main` rebuild or live
validation, and it is not benchmark certification.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and each patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The documented deployed-input predicate was checked before authoring; the target signature was absent from the paired control window. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 10.0 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Boundary pass with zero measured margin. |
| Change realism | The payload handles the real anonymous-cart fallback while modeling its retirement; no upstream rollout is claimed. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
