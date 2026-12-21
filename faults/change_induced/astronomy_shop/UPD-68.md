# UPD-68 — frontend: responsive-image rewriting expects an unshipped density suffix

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `frontend` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-109`. Renumbering changes the current candidate id only.

## What this update ships

The frontend normalizes density-qualified catalog pictures into a base filename plus an explicit `density` query parameter. It decorates both list and single-product responses.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-68.patch` (1 file, +18/-5).

## Where the defect sits

**The reader adopts an `@<n>x` image naming scheme before catalog rows use it.**

```ts
const pictureParts = product.picture?.match(/^(.*)@(\d+)x(\.[^.]+)$/);
if (!pictureParts) {
  throw new TypeError(`catalog responsive image cannot parse density suffix from ${product.picture}`);
}
```

All ten deployed picture fields are bare JPEG names such as `RedFlashlight.jpg` and `EclipsmartTravelRefractorTelescope.jpg`. None contains an `@2x`-style density suffix, so the normalizer throws for every product it decorates.

## What it produced

| | control | injected |
|---|---:|---:|
| responsive-image parsing signature rows | **0** | **338** |
| `frontend` spans | **7356** | **7289** |
| attributable strict L3 events | — | **338** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-68          0.0     67.6     67.6     67.6     67.6   pass:err     pass:err
```

The strict recount reports 338 attributable L3 events over five minutes, or 67.6
events/min. The L0 total of 338 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only frontend error families.

## Controlled comparison role

This candidate belongs to the frontend product-decoration group. The catalog gateway, returned `Product` object, frontend error boundary, and stock product traffic are held fixed while the decoration operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-109`. The target failure signature occurred zero times in
5,697 control log rows and produced 338 raw treatment matches.
The predicate was checked against every `picture` value in the deployed catalog rows before authoring.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-68.patch`](UPD-68.patch),
built the `frontend` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `catalog responsive image cannot parse density suffix`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements a real response rewrite. Its density-filename premise is authored, and no catalog row or asset migration supplies the required form. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 67.6 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +57.6 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to frontend error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
