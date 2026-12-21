# UPD-92 — recommendation: a numeric reranker converts opaque catalog ids to floats

> **SoCC'22 main type:** code · **subtype:** Datatype, validation, exception handling
> **Service:** `recommendation` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-133`. Renumbering changes the current candidate id only.

## What this update ships

The service adds a post-model reranker that sorts the five-product slate by a numeric product weight before display.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-92.patch` (1 file, +13).

## Where the defect sits

**The reranker treats the product identifier itself as the numeric weight.**

```python
numeric_product_ids = np.asarray(prod_list, dtype=np.float32)
order = np.argsort(numeric_product_ids)[::-1]
```

Model results are opaque identifiers such as `OLJCESPC7Z`, not decimal strings. NumPy raises `ValueError` while converting the first nonnumeric id.

## What it produced

| | control | injected |
|---|---:|---:|
| numeric-reranker conversion signature rows | **0** | **318** |
| `recommendation` spans | **712** | **610** |
| attributable strict L3 events | — | **318** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-92          0.0     95.4     95.4     74.2     63.6   pass:err     pass:err
```

The strict recount reports 318 attributable L3 events over five minutes, or 63.6
events/min. The L0 total of 477 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only recommendation and direct frontend-consumer error families.

## Controlled comparison role

This candidate belongs to the recommendation post-retrieval group. The Python RPC boundary, stock recommendation caller, five-result model cap, and frontend propagation path are held fixed while the new slate operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-133`. The target failure signature occurred zero times in
6,452 control log rows and produced 318 raw treatment matches.
The trigger was checked against the ten catalog ids returned through the model and fallback paths.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-92.patch`](UPD-92.patch),
built the `recommendation` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `recommendation numeric reranker cannot convert catalog ids to float weights`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements a distinct post-model ordering stage. The defect confuses a real identifier with a missing score field. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 63.6 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +53.6 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to recommendation and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
