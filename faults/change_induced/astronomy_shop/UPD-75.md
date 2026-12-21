# UPD-75 — cart: bundle allocation creates duplicate keys for multi-unit lines

> **SoCC'22 main type:** code · **subtype:** Code change or buggy features
> **Service:** `cart` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-116`. Renumbering changes the current candidate id only.

## What this update ships

A buy-three-get-one bundle allocates requested units, derives the bonus count, and stores the original plus bonus quantity. The allocation map is also intended for a later warehouse handoff.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-75.patch` (1 file, +22/-1).

## Where the defect sits

**Every unit is inserted into a dictionary under the same product-id key.**

```csharp
var campaignUnits = Enumerable.Range(0, request.Item.Quantity).ToDictionary(
    _ => request.Item.ProductId,
    unitIndex => unitIndex);
```

The stock workload selects quantities from `[1, 2, 3, 4, 5, 10]`. Quantity one produces one key, but the other five choices attempt to add the same key again and raise `ArgumentException` before bonus arithmetic or storage.

## What it produced

| | control | injected |
|---|---:|---:|
| duplicate-allocation failure signature rows | **0** | **77** |
| `cart` spans | **1459** | **557** |
| attributable strict L3 events | — | **173** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-75          0.0    130.8    130.8     50.0     34.6   pass:err     pass:err
```

The strict recount reports 173 attributable L3 events over five minutes, or 34.6
events/min. The L0 total of 654 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only cart and direct frontend-consumer error families.

## Controlled comparison role

This candidate belongs to the cart contract-and-campaign group. The C# service, stock cart caller, frontend propagation path, and paired-window protocol are held fixed while the new cart operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-116`. The target failure signature occurred zero times in
7,266 control log rows and produced 77 raw treatment matches.
The predicate was checked against the six literal quantity choices in the deployed Locust task before authoring.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-75.patch`](UPD-75.patch),
built the `cart` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `cart bundle campaign cannot allocate more than one unit for product`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements bundle arithmetic and an allocation data structure in the real write path. The regression is an ordinary non-unique dictionary-key choice. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 34.6 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +24.6 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to cart and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
