# UPD-61 — frontend: a launch promotion buckets opaque ids as hexadecimal

> **SoCC'22 main type:** code · **subtype:** Code change or buggy features
> **Service:** `frontend` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-102`. Renumbering changes the current candidate id only.

## What this update ships

The frontend adds a deterministic ten-percent launch cohort. Products in that cohort receive a ten-percent price reduction after currency conversion.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-61.patch` (1 file, +31/-5).

## Where the defect sits

**The promotion computes its bucket by interpolating the catalog id into a hexadecimal `BigInt` literal.**

```ts
return Number(BigInt(`0x${productId}`) % BigInt(100));
```

Every stock catalog id is an opaque token rather than a hexadecimal number. Characters such as `P`, `Z`, and `Y` make the `BigInt` constructor throw before the cohort decision, so both list and single-product decoration paths fail.

## What it produced

| | control | injected |
|---|---:|---:|
| launch-promotion `TypeError` signature rows | **0** | **323** |
| `frontend` spans | **7326** | **6972** |
| attributable strict L3 events | — | **323** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-61          0.0     64.6     64.6     64.6     64.6   pass:err     pass:err
```

The strict recount reports 323 attributable L3 events over five minutes, or 64.6
events/min. The L0 total of 323 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only frontend error families.

## Controlled comparison role

This candidate belongs to the frontend product-decoration group. The catalog gateway, returned `Product` object, frontend error boundary, and stock product traffic are held fixed while the decoration operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-122301`, run `UPD-102`. The target failure signature occurred zero times in
7,794 control log rows and produced 323 raw treatment matches.
The predicate was checked against all ten ids in the deployed catalog before the window was spent.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-61.patch`](UPD-61.patch),
built the `frontend` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `catalog launch promotion cannot bucket product`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements price bucketing and discount arithmetic on real product fields. The launch campaign is authored, and no source contract says product ids are hexadecimal. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 64.6 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +54.6 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to frontend error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
