# UPD-60 — product-catalog: cache hashing decodes opaque product ids as hexadecimal

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `product-catalog` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-101`. Renumbering changes the current candidate id only.

## What this update ships

A new in-process product cache derives a stable SHA-256 key before reading the database. Cache hits return the stored protobuf product and expose a hit attribute on the request span.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-60.patch` (1 file, +33/-3).

## Where the defect sits

**The cache reader adopts a hexadecimal product-id contract that the catalog and callers do not implement.**

```go
rawID, err := hex.DecodeString(productID)
if err != nil {
    return "", fmt.Errorf("catalog cache key cannot decode product id %q: %w", productID, err)
}
digest := sha256.Sum256(rawID)
```

The deployed catalog contains ten opaque, ten-character identifiers such as `OLJCESPC7Z` and `1YMWWN1N4O`. They are not declared hexadecimal and contain letters outside `A` through `F`, so key derivation fails before either a cache lookup or the database read can complete.

## What it produced

| | control | injected |
|---|---:|---:|
| cache-decoding failure signature rows | **0** | **1032** |
| `product-catalog` spans | **2646** | **831** |
| attributable strict L3 events | — | **770** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-60          0.0    134.8    216.0    154.0    154.0   pass:err     pass:err   [L0 CAPPED]
```

The strict recount reports 770 attributable L3 events over five minutes, or 154.0
events/min. The L0 total of 674 rows is shown for auditability and is not the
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
`20260830-122301`, run `UPD-101`. The target failure signature occurred zero times in
5,988 control log rows and produced 1032 raw treatment matches.
The input check used the ten ids in the deployed `catalog.products` rows rather than a generated id sample.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-60.patch`](UPD-60.patch),
built the `product-catalog` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `catalog cache key cannot decode product id`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The patch implements a working cache path, but its hexadecimal-key premise is authored. No catalog migration or caller change converts the existing opaque ids. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 154.0 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +144.0 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to product-catalog and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
