# UPD-69 — product-catalog: a structured-copy reader lands before the JSON backfill

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `product-catalog` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-110`. Renumbering changes the current candidate id only.

## What this update ships

Catalog descriptions gain a structured `summary` and `warranty_months` representation. The service decodes that object and renders a compact customer-facing sentence.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-69.patch` (1 file, +25).

## Where the defect sits

**The service starts decoding JSON while every stored description is still plain prose.**

```go
if err := json.Unmarshal([]byte(product.Description), &description); err != nil {
    return fmt.Errorf("catalog structured copy cannot decode product description for %s: %w", product.Id, err)
}
```

The ten deployed descriptions begin with ordinary text such as `The National Park Foundation's...`; none is a JSON object with `summary` and `warranty_months`. Decoding fails before `GetProduct` returns.

## What it produced

| | control | injected |
|---|---:|---:|
| structured-copy decoding signature rows | **0** | **1077** |
| `product-catalog` spans | **3002** | **1698** |
| attributable strict L3 events | — | **814** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-69          0.0    161.4    228.6    162.8    162.8   pass:err     pass:err   [L0 CAPPED]
```

The strict recount reports 814 attributable L3 events over five minutes, or 162.8
events/min. The L0 total of 807 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only product-catalog and direct frontend-consumer error families.

The steady treatment trace summary no longer contained `accounting`, `currency`, `email`, `fraud-detection`, `quote`, and `shipping`. This is a call-path observation, not evidence that those services were unhealthy.

## Controlled comparison role

This candidate belongs to the product-catalog response-transformation group. The source file, `GetProduct` boundary, stock product row, Go rendering, and direct frontend consumer are held fixed while the incompatible transformation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-110`. The target failure signature occurred zero times in
7,380 control log rows and produced 1077 raw treatment matches.
All ten `catalog.products.description` values were inspected; no structured-copy row or writer migration was present.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-69.patch`](UPD-69.patch),
built the `product-catalog` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `catalog structured copy cannot decode product description`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The patch implements a structured-copy reader and renderer. The defect is rollout ordering: the reader ships without the data backfill it requires. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 162.8 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +152.8 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to product-catalog and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
