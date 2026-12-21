# UPD-64 — recommendation: carousel rotation reads a legacy id fragment as a UUID

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `recommendation` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-105`. Renumbering changes the current candidate id only.

## What this update ships

The recommendation service adds a stable carousel rotation. It derives an offset from the source product and rotates the five-result slate before returning it.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-64.patch` (1 file, +20).

## Where the defect sits

**The new feature consumes the raw protobuf field before the service's existing compatibility normalization.**

```python
rotation_seed = uuid.UUID(request.product_ids[0]).int
rotation_offset = rotation_seed % len(prod_list)
prod_list = prod_list[rotation_offset:] + prod_list[:rotation_offset]
```

A single `productIds` query value is a scalar at the frontend API boundary despite its TypeScript cast. The protobuf encoder iterates it into ten one-character entries, and the recommendation service normally joins those entries back into one id. The patch instead reads element zero; the observed source value was a character such as `O`, not a UUID.

## What it produced

| | control | injected |
|---|---:|---:|
| carousel UUID-rotation failure signature rows | **0** | **246** |
| `recommendation` spans | **800** | **476** |
| attributable strict L3 events | — | **205** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-64          0.0     59.2     65.6     49.2     41.0   pass:err     pass:err   [L0 CAPPED]
```

The strict recount reports 205 attributable L3 events over five minutes, or 41.0
events/min. The L0 total of 296 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only recommendation and direct frontend-consumer error families.

## Controlled comparison role

This candidate belongs to the recommendation post-retrieval group. The Python RPC boundary, stock recommendation caller, five-result model cap, and frontend propagation path are held fixed while the new slate operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-105`. The target failure signature occurred zero times in
7,732 control log rows and produced 246 raw treatment matches.
The raw character-wise request shape was confirmed in treatment logs and in the existing `''.join(request_product_ids)` compatibility path.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-64.patch`](UPD-64.patch),
built the `recommendation` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `recommendation carousel cannot derive UUID rotation from source product`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The carousel rotation is functional feature code. It is inserted before a real legacy-normalization boundary and also assumes UUIDs even though catalog ids are opaque tokens. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 41.0 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +31.0 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to recommendation and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
