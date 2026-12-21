# UPD-93 — ad: campaign tracking treats relative redirects as absolute URLs

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `ad` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-134`. Renumbering changes the current candidate id only.

## What this update ships

The ad service appends a campaign query parameter to both category and discovery redirects before returning the creative.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-93.patch` (1 file, +24/-2).

## Where the defect sits

**The tracking helper uses Java's absolute-URL constructor on existing site-relative inventory paths.**

```java
URL redirect = new URL(ad.getRedirectUrl());
```

All seven stock ads use redirects of the form `/product/<id>`. They have no scheme or host, so `new URL` raises `MalformedURLException` before the query parameter is appended.

## What it produced

| | control | injected |
|---|---:|---:|
| relative-redirect tracking signature rows | **0** | **129** |
| `ad` spans | **610** | **263** |
| attributable strict L3 events | — | **257** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-93          0.0     75.0     77.0     68.4     51.4   pass:err     pass:err   [L0 CAPPED]
```

The strict recount reports 257 attributable L3 events over five minutes, or 51.4
events/min. The L0 total of 375 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only ad and direct frontend-consumer error families.

## Controlled comparison role

This candidate belongs to the ad creative-transformation group. The Java service, stock category traffic, gRPC escape boundary, and frontend propagation path are held fixed while the new ad operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-134`. The target failure signature occurred zero times in
6,626 control log rows and produced 129 raw treatment matches.
Every redirect literal in `createAdsMap()` was checked; all seven begin with `/product/`.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-93.patch`](UPD-93.patch),
built the `ad` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `ad tracking cannot append campaign parameters to relative redirect`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements campaign tracking on both real selection paths. It lands before any inventory migration to absolute redirects and omits a base URL. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 51.4 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +41.4 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to ad and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
