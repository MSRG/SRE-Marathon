# UPD-96 — frontend: an image cache buster parses a relative path without a base URL

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `frontend` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-137`. Renumbering changes the current candidate id only.

## What this update ships

The frontend adds the product id as a cache-version query parameter to catalog picture URLs.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-96.patch` (1 file, +15/-5).

## Where the defect sits

**The URL constructor is used in absolute-only form before catalog pictures migrate away from relative filenames.**

```ts
const picture = new URL(product.picture);
picture.searchParams.set('v', product.id);
```

All ten deployed picture values are relative filenames such as `RedFlashlight.jpg`. Without a base URL, the server-side URL constructor rejects every value before the query parameter is added.

## What it produced

| | control | injected |
|---|---:|---:|
| relative-picture cache-buster signature rows | **0** | **347** |
| `frontend` spans | **8157** | **7881** |
| attributable strict L3 events | — | **347** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-96          0.0     69.4     69.4     69.4     69.4   pass:err     pass:err
```

The strict recount reports 347 attributable L3 events over five minutes, or 69.4
events/min. The L0 total of 347 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only frontend error families.

## Controlled comparison role

This candidate belongs to the frontend product-decoration group. The catalog gateway, returned `Product` object, frontend error boundary, and stock product traffic are held fixed while the decoration operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-137`. The target failure signature occurred zero times in
8,304 control log rows and produced 347 raw treatment matches.
Every deployed `picture` field was checked; none carries a scheme, host, or leading base path.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-96.patch`](UPD-96.patch),
built the `frontend` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `catalog image cache buster cannot version a relative picture URL`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements cache-version rewriting on a real field. It lands before a CDN/absolute-URL migration and omits the deployed storefront base. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 69.4 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +59.4 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to frontend error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
