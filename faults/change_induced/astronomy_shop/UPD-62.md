# UPD-62 — cart: primary-item ordering assumes every cart is non-empty

> **SoCC'22 main type:** code · **subtype:** Code change or buggy features
> **Service:** `cart` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-103`. Renumbering changes the current candidate id only.

## What this update ships

The cart read path promotes the highest-quantity line to the front before computing the total. It also records the selected product on the server span.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-62.patch` (1 file, +6).

## Where the defect sits

**The ordering feature calls `First()` without preserving the valid empty-cart case.**

```csharp
var primaryItem = cart.Items.OrderByDescending(item => item.Quantity).First();
cart.Items.Remove(primaryItem);
cart.Items.Insert(0, primaryItem);
```

Stock `GET /api/cart` traffic reaches carts with zero lines. LINQ raises `InvalidOperationException: Sequence contains no elements` before the existing loop can return the ordinary empty response.

## What it produced

| | control | injected |
|---|---:|---:|
| terminal `Sequence contains no elements` signature rows | **0** | **42** |
| `cart` spans | **1180** | **497** |
| attributable strict L3 events | — | **116** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-62          0.0     71.6     71.6     31.6     23.2   pass:err     pass:err
```

The strict recount reports 116 attributable L3 events over five minutes, or 23.2
events/min. The L0 total of 358 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only cart and direct frontend-consumer error families.

## Controlled comparison role

This candidate belongs to the cart contract-and-campaign group. The C# service, stock cart caller, frontend propagation path, and paired-window protocol are held fixed while the new cart operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-122301`, run `UPD-103`. The target failure signature occurred zero times in
7,074 control log rows and produced 42 raw treatment matches.
The valid empty state was verified on the stock read path; the treatment then produced 42 exact terminal exceptions and their direct caller renderings.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-62.patch`](UPD-62.patch),
built the `cart` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `app.cart.primary_product`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The patch implements an ordering feature in the real `GetCart` handler. Empty carts are already valid in that handler, and the regression is the missing empty-case branch. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 23.2 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +13.2 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to cart and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
