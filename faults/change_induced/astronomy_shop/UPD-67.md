# UPD-67 — ad: daypart rotation treats category names as time zones

> **SoCC'22 main type:** code · **subtype:** Datatype, validation, exception handling
> **Service:** `ad` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-108`. Renumbering changes the current candidate id only.

## What this update ships

A daypart feature rotates category ads from the local hour so the leading creative changes during the day. The selected offset is added to the current span.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-67.patch` (1 file, +18/-1).

## Where the defect sits

**The implementation sends an ad category directly to the IANA time-zone resolver.**

```java
int rotationOffset =
    LocalTime.now(ZoneId.of(category)).getHour() % Math.max(ads.size(), 1);
```

Stock categories such as `accessories`, `telescopes`, and `travel` are inventory keys, not IANA zone ids. `ZoneId.of` therefore raises `DateTimeException` before the list can be rotated.

## What it produced

| | control | injected |
|---|---:|---:|
| daypart time-zone failure signature rows | **0** | **70** |
| `ad` spans | **420** | **240** |
| attributable strict L3 events | — | **175** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-67          0.0     49.6     56.0     49.0     35.0   pass:err     pass:err   [L0 CAPPED]
```

The strict recount reports 175 attributable L3 events over five minutes, or 35.0
events/min. The L0 total of 248 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only ad and direct frontend-consumer error families.

## Controlled comparison role

This candidate belongs to the ad creative-transformation group. The Java service, stock category traffic, gRPC escape boundary, and frontend propagation path are held fixed while the new ad operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-108`. The target failure signature occurred zero times in
7,133 control log rows and produced 70 raw treatment matches.
The input check used the stock category list and the keys in `createAdsMap()`; no category was an IANA zone.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-67.patch`](UPD-67.patch),
built the `ad` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `ad daypart schedule cannot use category as time zone`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements a daypart rotation at the real selection boundary. The category-to-zone mapping is missing rather than enforced by a validation-only change. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 35.0 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +25.0 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to ad and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
