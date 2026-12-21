# UPD-74 — recommendation: seed alignment compares raw character fragments with five results

> **SoCC'22 main type:** code · **subtype:** Code dependency
> **Service:** `recommendation` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-115`. Renumbering changes the current candidate id only.

## What this update ships

A slate-cleanup feature pairs source products with model results by position and removes a result when it equals its source. Strict zipping is intended to catch a model contract drift.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-74.patch` (1 file, +15).

## Where the defect sits

**The feature compares the pre-normalized request container with the post-normalized model row.**

```python
seed_result_pairs = list(zip(request.product_ids, prod_list, strict=True))
```

The direct single-product API path becomes ten one-character protobuf entries before the recommendation service joins it back into one id. The model returns its configured five results. Strict zipping therefore sees ten raw entries and five results rather than one normalized seed and five results.

## What it produced

| | control | injected |
|---|---:|---:|
| seed/result alignment failure signature rows | **0** | **216** |
| `recommendation` spans | **777** | **376** |
| attributable strict L3 events | — | **180** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-74          0.0     57.6     57.6     43.2     36.0   pass:err     pass:err
```

The strict recount reports 180 attributable L3 events over five minutes, or 36.0
events/min. The L0 total of 288 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only recommendation and direct frontend-consumer error families.

## Controlled comparison role

This candidate belongs to the recommendation post-retrieval group. The Python RPC boundary, stock recommendation caller, five-result model cap, and frontend propagation path are held fixed while the new slate operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-115`. The target failure signature occurred zero times in
7,124 control log rows and produced 216 raw treatment matches.
Treatment records state the concrete mismatch as `10 seeds, 5 results`; the five-result cap is `max_responses = 5` in the source.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-74.patch`](UPD-74.patch),
built the `recommendation` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `recommendation seed alignment cannot pair request and result counts`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements positional slate cleanup. The defect crosses the service's real compatibility normalizer and then treats two different representations as one dependency contract. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 36.0 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +26.0 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to recommendation and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
