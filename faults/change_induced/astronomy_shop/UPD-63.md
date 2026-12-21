# UPD-63 — ad: creative rotation parses category names as hexadecimal

> **SoCC'22 main type:** code · **subtype:** Code change or buggy features
> **Service:** `ad` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-104`. Renumbering changes the current candidate id only.

## What this update ships

Category-specific ads are copied into a mutable list and rotated to vary which creative appears first. The chosen offset is recorded on the current span.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-63.patch` (1 file, +5/-1).

## Where the defect sits

**The rotation seed parses a semantic category name as a base-16 integer.**

```java
int rotationOffset = Integer.parseInt(category, 16) % Math.max(ads.size(), 1);
Collections.rotate(ads, -rotationOffset);
```

The stock workload sends names such as `binoculars`, `telescopes`, `accessories`, `assembly`, and `travel`. These are the real `adsMap` keys, not hexadecimal strings, so Java raises `NumberFormatException` on the category path.

## What it produced

| | control | injected |
|---|---:|---:|
| terminal `NumberFormatException` signature rows | **0** | **48** |
| `ad` spans | **380** | **301** |
| attributable strict L3 events | — | **144** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-63          0.0     54.8     57.6     38.4     28.8   pass:err     pass:err   [L0 CAPPED]
```

The strict recount reports 144 attributable L3 events over five minutes, or 28.8
events/min. The L0 total of 274 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only ad and direct frontend-consumer error families.

## Controlled comparison role

This candidate belongs to the ad creative-transformation group. The Java service, stock category traffic, gRPC escape boundary, and frontend propagation path are held fixed while the new ad operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-122301`, run `UPD-104`. The target failure signature occurred zero times in
6,141 control log rows and produced 48 raw treatment matches.
The trigger check used the category list in the stock Locust workload and the matching keys in `createAdsMap()`.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-63.patch`](UPD-63.patch),
built the `ad` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `app.ads.rotation.offset`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements list rotation at the real creative-selection point. The numeric category premise is authored and no producer or inventory migration supplies it. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 28.8 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +18.8 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to ad and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
