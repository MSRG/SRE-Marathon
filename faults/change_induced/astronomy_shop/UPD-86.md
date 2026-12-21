# UPD-86 — recommendation: a slate cache uses a mutable list as its dictionary key

> **SoCC'22 main type:** code · **subtype:** Datatype, validation, exception handling
> **Service:** `recommendation` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-127`. Renumbering changes the current candidate id only.

## What this update ships

The service adds a process-local slate cache so repeated source rows retain their order while the model refreshes.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-86.patch` (1 file, +16).

## Where the defect sits

**The code explicitly converts the protobuf field to a list and then uses that list as a mapping key.**

```python
source_products = list(request.product_ids)
cached_slate = recommendation_slate_cache.get(source_products)
```

Python lists are mutable and unhashable. The first cache lookup raises `TypeError` before either the miss path or a later hit can execute.

## What it produced

| | control | injected |
|---|---:|---:|
| unhashable slate-key signature rows | **0** | **270** |
| `recommendation` spans | **796** | **637** |
| attributable strict L3 events | — | **270** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-86          0.0     90.0     90.0     63.0     54.0   pass:err     pass:err
```

The strict recount reports 270 attributable L3 events over five minutes, or 54.0
events/min. The L0 total of 450 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only recommendation and direct frontend-consumer error families.

## Controlled comparison role

This candidate belongs to the recommendation post-retrieval group. The Python RPC boundary, stock recommendation caller, five-result model cap, and frontend propagation path are held fixed while the new slate operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-127`. The target failure signature occurred zero times in
6,821 control log rows and produced 270 raw treatment matches.
The failure is independent of product values and follows the concrete `list(...)` conversion in the patch.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-86.patch`](UPD-86.patch),
built the `recommendation` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `recommendation slate cache cannot hash repeated product field`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements cache read, miss, write, and hit behavior. Its local bug is choosing an unhashable key representation. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 54.0 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +44.0 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to recommendation and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
