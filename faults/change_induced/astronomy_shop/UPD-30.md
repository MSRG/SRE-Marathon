# UPD-30 — cart: stored as JSON, read as protobuf

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `cart` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-51`. Renumbering changes the current candidate id only.

## What this update ships

Every question about a cart ended with somebody decoding a protobuf blob out of Valkey by hand.
Carts are now stored as JSON so they can be read in place.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-30.patch` (1 file, +8 / −1).

## Where the defect sits

**Only the write changed.**

```csharp
var stored = JsonFormatter.Default.Format(cart);
await db.HashSetAsync(userId, new[]{ new HashEntry(CartFieldName, stored) });
```

Every reader still calls `Cart.Parser.ParseFrom`, in `GetCartAsync` and again inside `AddItemAsync`
where an existing cart is read before the new line is added. So the first write of a cart succeeds
and everything that touches it afterwards fails.

This storage-format mismatch has a delayed trigger: the first write succeeds, and nothing fails
until a later operation reads the value back. The observable failure is therefore one request away
from the write that introduced the incompatible representation.

## The signature blames the wrong thing

```
Can't access cart storage. Google.Protobuf.InvalidProtocolBufferException: Protocol message …
```

The leading sentence is the cart service's own wrapper, and it says the storage is unreachable.
Valkey is up, reachable, and holding exactly what it was asked to hold. An operator who reads the
first clause goes to look at Valkey; the second clause is the true one, and it is the half that gets
truncated in most views.

## What it produced

| | control | injected |
|---|---:|---:|
| `InvalidProtocolBufferException` (cart) | **0** | **113** |
| `FAILED_PRECONDITION: Can't access cart storage` (frontend) | **0** | **83** |
| cart error lines in the window | 0 | **226** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-30          0.0    90.4    90.4    45.2    45.2   pass:err     pass:err
```

Halved at L2 in the usual C# way, the template folded onto its rendering.

At 22.6 failures a minute this is louder than the estimate of about 14, because both readers are on
the hot path: `GetCartAsync` for the cart view and checkout, and `AddItemAsync` for the second and
subsequent lines of a multi-item order.

## Provenance

The two read sites were read out of `ValkeyCartStore` before the patch was written, so it was known
that changing the write alone breaks both. The rate was estimated from the checkout and multi-add
paths and came in higher, which is the direction that costs nothing.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-30.patch`](UPD-30.patch) to the
pinned source revision named above and building the `cart` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `cart` → `Storing cart as readable JSON for userId`.

The patched workload then received stock traffic during one fixed 300-second treatment window,
paired with one fixed 300-second control window. The observed effect and applicable qualification
basis are reported above. Renumbering did not rebuild or re-measure the unchanged patch.

This record does not provide a current-`main` operational binding. Deployment rollout, recovery,
and current-pin live validation belong to a separate integration change.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and each patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The documented deployed-input predicate was checked before authoring; the target signature was absent from the paired control window. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 45.2 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +35.2/min in this window. |
| Change realism | The payload writes real cart values as readable JSON but leaves existing protobuf read paths unchanged; the support motivation is authored. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
