# UPD-84 — frontend: a category index treats scalar strings as key-value entries

> **SoCC'22 main type:** code · **subtype:** Code dependency
> **Service:** `frontend` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-125`. Renumbering changes the current candidate id only.

## What this update ships

The frontend builds a category membership index and writes its keys back as a normalized category list.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-84.patch` (1 file, +15/-5).

## Where the defect sits

**A repeated string field is cast to an array of two-element entries without changing its runtime representation.**

```ts
const categoryEntries = product.categories as unknown as Array<readonly [string, boolean]>;
const categoryIndex = Object.fromEntries(categoryEntries);
```

The protobuf field contains scalar values such as `'telescopes'` and `'accessories'`. `Object.fromEntries` requires each outer element to be a key-value entry object, so it rejects the scalar string element.

## What it produced

| | control | injected |
|---|---:|---:|
| scalar-category entry failure signature rows | **0** | **317** |
| `frontend` spans | **6738** | **6503** |
| attributable strict L3 events | — | **317** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-84          0.0     63.4     63.4     63.4     63.4   pass:err     pass:err
```

The strict recount reports 317 attributable L3 events over five minutes, or 63.4
events/min. The L0 total of 317 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only frontend error families.

## Controlled comparison role

This candidate belongs to the frontend product-decoration group. The catalog gateway, returned `Product` object, frontend error boundary, and stock product traffic are held fixed while the decoration operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-125`. The target failure signature occurred zero times in
6,161 control log rows and produced 317 raw treatment matches.
The runtime shape comes from the generated `Product.categories: string[]` contract and the deployed catalog rows.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-84.patch`](UPD-84.patch),
built the `frontend` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `catalog category index cannot build entries from scalar categories`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements a category index on a real response field. The defect is a type assertion that suppresses the actual dependency contract instead of transforming it. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 63.4 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +53.4 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to frontend error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
