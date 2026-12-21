# UPD-90 — frontend: structured product data contains a non-JSON `BigInt`

> **SoCC'22 main type:** code · **subtype:** Code dependency
> **Service:** `frontend` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-131`. Renumbering changes the current candidate id only.

## What this update ships

The frontend appends machine-readable product data containing the sku and exact nanounit price to each description.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-90.patch` (1 file, +21/-5).

## Where the defect sits

**The exact-price value remains a JavaScript `BigInt` when passed to `JSON.stringify`.**

```ts
const priceNanos = BigInt(product.priceUsd?.units ?? 0) * BigInt(1_000_000_000) +
  BigInt(product.priceUsd?.nanos ?? 0);
const structuredData = JSON.stringify({ type: 'Product', sku: product.id, priceNanos });
```

Native JSON serialization has no representation for `BigInt`. Every product has a price object, and even a zero `BigInt` raises before the description can be returned.

## What it produced

| | control | injected |
|---|---:|---:|
| BigInt serialization failure signature rows | **0** | **345** |
| `frontend` spans | **6911** | **7497** |
| attributable strict L3 events | — | **345** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-90          0.0     69.0     69.0     69.0     69.0   pass:err     pass:err
```

The strict recount reports 345 attributable L3 events over five minutes, or 69.0
events/min. The L0 total of 345 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only frontend error families.

## Controlled comparison role

This candidate belongs to the frontend product-decoration group. The catalog gateway, returned `Product` object, frontend error boundary, and stock product traffic are held fixed while the decoration operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-131`. The target failure signature occurred zero times in
6,695 control log rows and produced 345 raw treatment matches.
The trigger follows the JavaScript JSON contract and the real two-field `Money` response used to construct `priceNanos`.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-90.patch`](UPD-90.patch),
built the `frontend` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `catalog structured data cannot serialize bigint price`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements exact-price structured data on real fields. The defect is an unsupported serialization type rather than a new policy gate. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 69.0 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +59.0 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to frontend error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
