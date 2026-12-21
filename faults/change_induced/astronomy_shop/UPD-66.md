# UPD-66 — cart: a bonus campaign parses opaque product tokens as UUIDs

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `cart` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-107`. Renumbering changes the current candidate id only.

## What this update ships

The cart write path adds a stable five-percent product cohort. Products in the cohort receive one bonus unit before the line is stored.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-66.patch` (1 file, +19/-1).

## Where the defect sits

**The cohort reader adopts a UUID product-id format before any catalog or caller migration.**

```csharp
var campaignProductId = Guid.Parse(request.Item.ProductId);
var bonusQuantity = campaignProductId.ToByteArray()[0] % 20 == 0 ? 1 : 0;
```

Stock cart writes use the same ten-character opaque tokens as the catalog, for example `OLJCESPC7Z`. None is a GUID string, so `Guid.Parse` fails before the store receives the line.

## What it produced

| | control | injected |
|---|---:|---:|
| bonus-campaign UUID failure signature rows | **0** | **101** |
| `cart` spans | **1345** | **456** |
| attributable strict L3 events | — | **229** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-66          0.0    192.6    192.6     66.0     45.8   pass:err     pass:err
```

The strict recount reports 229 attributable L3 events over five minutes, or 45.8
events/min. The L0 total of 963 rows is shown for auditability and is not the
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
`20260830-132746`, run `UPD-107`. The target failure signature occurred zero times in
7,201 control log rows and produced 101 raw treatment matches.
The trigger check used the ten ids in the load generator and catalog; no UUID-form product id was present.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-66.patch`](UPD-66.patch),
built the `cart` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `cart bonus campaign cannot parse product id`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements cohorting and quantity adjustment in the real `AddItem` handler. The UUID premise is authored and no producer, parser, or stored-key migration supplies it. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 45.8 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +35.8 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to cart and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
