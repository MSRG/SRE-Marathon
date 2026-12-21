# UPD-99 — ad: a base36 creative bucket overflows Java's 32-bit integer

> **SoCC'22 main type:** code · **subtype:** Datatype, validation, exception handling
> **Service:** `ad` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-140`. Renumbering changes the current candidate id only.

## What this update ships

The ad service extracts the product token from each redirect, assigns one of two stable creative variants, and prefixes the selected variant in the copy.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-99.patch` (1 file, +19/-2).

## Where the defect sits

**The base36 token is parsed into a signed 32-bit `int` even though ten base36 digits exceed that range.**

```java
int bucket = Math.floorMod(Integer.parseInt(productId, 36), 2);
```

The seven ad redirects point at ten-character catalog tokens. Their base36 numeric values exceed `2,147,483,647`, so `Integer.parseInt(..., 36)` raises `NumberFormatException` for every selected creative.

## What it produced

| | control | injected |
|---|---:|---:|
| 32-bit creative-bucket signature rows | **0** | **135** |
| `ad` spans | **566** | **251** |
| attributable strict L3 events | — | **270** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-99          0.0     97.8     99.0     72.0     54.0   pass:err     pass:err   [L0 CAPPED]
```

The strict recount reports 270 attributable L3 events over five minutes, or 54.0
events/min. The L0 total of 489 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only ad and direct frontend-consumer error families.

## Controlled comparison role

This candidate belongs to the ad creative-transformation group. The Java service, stock category traffic, gRPC escape boundary, and frontend propagation path are held fixed while the new ad operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-140`. The target failure signature occurred zero times in
7,396 control log rows and produced 135 raw treatment matches.
All seven redirect tokens were converted before authoring; each exceeds Java's signed-int maximum.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-99.patch`](UPD-99.patch),
built the `ad` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `ad creative variant cannot fit base36 product id in 32-bit bucket`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements deterministic creative variants on real redirect ids. The regression is selecting a numeric type too narrow for the existing identifier width. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 54.0 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +44.0 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to ad and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
