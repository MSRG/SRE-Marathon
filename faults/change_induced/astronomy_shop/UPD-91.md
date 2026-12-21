# UPD-91 — product-catalog: an ISO numeric label parses the alphabetic currency field

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `product-catalog` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-132`. Renumbering changes the current candidate id only.

## What this update ships

Product descriptions gain an ISO-4217 numeric currency label before they are returned.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-91.patch` (1 file, +21).

## Where the defect sits

**The labeler parses the existing alphabetic currency code as if the field already carried the numeric code.**

```go
numericCode, err := strconv.Atoi(product.PriceUsd.CurrencyCode)
```

Every deployed product has `CurrencyCode == "USD"`. `strconv.Atoi` rejects that alphabetic value before the label can be formatted.

## What it produced

| | control | injected |
|---|---:|---:|
| alphabetic-currency parsing signature rows | **0** | **1124** |
| `product-catalog` spans | **2896** | **1760** |
| attributable strict L3 events | — | **844** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-91          0.0    237.6    237.6    168.8    168.8   pass:err     pass:err
```

The strict recount reports 844 attributable L3 events over five minutes, or 168.8
events/min. The L0 total of 1188 rows is shown for auditability and is not the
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
`20260830-135904`, run `UPD-132`. The target failure signature occurred zero times in
7,748 control log rows and produced 1124 raw treatment matches.
All ten deployed price rows were checked and use `USD`; no numeric-code column or migration exists.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-91.patch`](UPD-91.patch),
built the `product-catalog` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `catalog price label cannot parse alphabetic currency`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements a visible standards label. The reader ships before the schema or producer supplies the distinct numeric ISO code it needs. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 168.8 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +158.8 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to product-catalog and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
