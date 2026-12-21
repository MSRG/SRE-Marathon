# UPD-81 — cart: a campaign decodes an unpadded opaque product token as Base64

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `cart` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-122`. Renumbering changes the current candidate id only.

## What this update ships

The cart adds a stable campaign cohort derived from product bytes. The first cohort receives one bonus unit before storage.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-81.patch` (1 file, +19/-1).

## Where the defect sits

**The cohort reader treats the existing ten-character product token as padded Base64.**

```csharp
var campaignBytes = Convert.FromBase64String(request.Item.ProductId);
var bonusQuantity = campaignBytes[0] % 10 == 0 ? 1 : 0;
```

Stock product ids are ten-character opaque tokens. Their length is not a multiple of four and the producer does not add Base64 padding, so `.NET` rejects them before a cohort byte exists.

## What it produced

| | control | injected |
|---|---:|---:|
| unpadded-token decoding signature rows | **0** | **76** |
| `cart` spans | **1386** | **320** |
| attributable strict L3 events | — | **173** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-81          0.0    130.0    130.0     49.8     34.6   pass:err     pass:err
```

The strict recount reports 173 attributable L3 events over five minutes, or 34.6
events/min. The L0 total of 650 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only cart and direct frontend-consumer error families.

The steady treatment trace summary no longer contained `accounting`, `currency`, `email`, `fraud-detection`, and `quote`. This is a call-path observation, not evidence that those services were unhealthy.

## Controlled comparison role

This candidate belongs to the cart contract-and-campaign group. The C# service, stock cart caller, frontend propagation path, and paired-window protocol are held fixed while the new cart operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-122`. The target failure signature occurred zero times in
6,645 control log rows and produced 76 raw treatment matches.
All ten ids in the stock workload and catalog have the same ten-character unpadded shape.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-81.patch`](UPD-81.patch),
built the `cart` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `cart campaign cannot decode unpadded product token`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements byte-derived cohorting and a quantity change. It lands before any id-encoding migration and mistakes an opaque field for Base64. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 34.6 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +24.6 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to cart and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
