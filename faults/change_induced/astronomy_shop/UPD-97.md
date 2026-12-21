# UPD-97 — product-catalog: a compressed-copy reader lands before the description backfill

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `product-catalog` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-138`. Renumbering changes the current candidate id only.

## What this update ships

The catalog decodes Base64-encoded gzip product copy and returns the decompressed description.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-97.patch` (1 file, +32).

## Where the defect sits

**The reader ships while the database still stores ordinary unencoded prose.**

```go
compressed, err := base64.StdEncoding.DecodeString(product.Description)
reader, err := gzip.NewReader(bytes.NewReader(compressed))
```

All ten deployed descriptions are plain text. Some fail standard Base64 decoding immediately; any text that decodes by alphabet accident still lacks a gzip header, so no row satisfies the complete reader contract.

## What it produced

| | control | injected |
|---|---:|---:|
| legacy-description Base64 signature rows | **0** | **1055** |
| `product-catalog` spans | **3126** | **1974** |
| attributable strict L3 events | — | **791** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-97          0.0    222.6    222.6    158.2    158.2   pass:err     pass:err
```

The strict recount reports 791 attributable L3 events over five minutes, or 158.2
events/min. The L0 total of 1113 rows is shown for auditability and is not the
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
`20260830-135904`, run `UPD-138`. The target failure signature occurred zero times in
6,742 control log rows and produced 1055 raw treatment matches.
All ten description rows were inspected; no encoder, compressed column, or backfill migration is present.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-97.patch`](UPD-97.patch),
built the `product-catalog` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `catalog compressed copy cannot decode legacy description as Base64`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements a complete Base64-plus-gzip reader. The defect is rollout ordering: neither its writer nor its data migration has shipped. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 158.2 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +148.2 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to product-catalog and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
