# UPD-95 — cart: a bundle table indexes request quantities directly

> **SoCC'22 main type:** code · **subtype:** Flags and constants
> **Service:** `cart` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-136`. Renumbering changes the current candidate id only.

## What this update ships

The cart adds a fixed bonus table for quantities one through three and stores the requested plus bonus units.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-95.patch` (1 file, +19/-1).

## Where the defect sits

**A zero-based three-element array is indexed by the one-based request quantity.**

```csharp
var bonusByQuantity = new[] { 0, 0, 1 };
var bonusQuantity = bonusByQuantity[request.Item.Quantity];
```

The stock workload selects quantities `[1, 2, 3, 4, 5, 10]`. One and two access valid indexes; three, four, five, and ten are outside the array and raise `IndexOutOfRangeException`.

## What it produced

| | control | injected |
|---|---:|---:|
| missing bundle-table entry signature rows | **0** | **65** |
| `cart` spans | **1274** | **863** |
| attributable strict L3 events | — | **146** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-95          0.0    110.4    110.4     42.2     29.2   pass:err     pass:err
```

The strict recount reports 146 attributable L3 events over five minutes, or 29.2
events/min. The L0 total of 552 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only cart and direct frontend-consumer error families.

## Controlled comparison role

This candidate belongs to the cart contract-and-campaign group. The C# service, stock cart caller, frontend propagation path, and paired-window protocol are held fixed while the new cart operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-136`. The target failure signature occurred zero times in
7,658 control log rows and produced 65 raw treatment matches.
The failure set was derived from all six literal quantity choices before measurement, including the two working values.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-95.patch`](UPD-95.patch),
built the `cart` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `cart bundle table has no entry for requested quantity`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements table-driven bonus arithmetic and preserves a partial working path. The regression is a table/index convention mismatch plus missing entries for supported quantities. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 29.2 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +19.2 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to cart and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
