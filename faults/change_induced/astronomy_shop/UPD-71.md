# UPD-71 — recommendation: experiment bucketing parses an empty short identity as a UUID

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `recommendation` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-112`. Renumbering changes the current candidate id only.

## What this update ships

The recommendation service adds a stable two-bucket ranking experiment. One bucket reverses the retrieved slate and records the experiment id on the span.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-71.patch` (1 file, +19).

## Where the defect sits

**The experiment derives a UUID from only the first eight characters of an identity that stock direct requests do not populate.**

```python
correlation_id = request.user_id[:8]
experiment_id = uuid.UUID(correlation_id)
```

The direct stock recommendation path reaches the service with an empty `user_id`. The truncated value is therefore also empty, and even a populated eight-character prefix would not be a complete UUID string.

## What it produced

| | control | injected |
|---|---:|---:|
| experiment-id parsing signature rows | **0** | **136** |
| `recommendation` spans | **792** | **344** |
| attributable strict L3 events | — | **170** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-71          0.0     47.6     47.6     40.8     34.0   pass:err     pass:err
```

The strict recount reports 170 attributable L3 events over five minutes, or 34.0
events/min. The L0 total of 238 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only recommendation and direct frontend-consumer error families.

## Controlled comparison role

This candidate belongs to the recommendation post-retrieval group. The Python RPC boundary, stock recommendation caller, five-result model cap, and frontend propagation path are held fixed while the new slate operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-112`. The target failure signature occurred zero times in
6,606 control log rows and produced 136 raw treatment matches.
The deployed request was inspected before authoring; treatment logs also record the empty value after the signature colon.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-71.patch`](UPD-71.patch),
built the `recommendation` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `recommendation experiment cannot parse truncated correlation id as UUID`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements bucket selection and a distinct ranking behavior. It lands before identity propagation and also truncates the value into an invalid UUID form. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 34.0 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +24.0 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to recommendation and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
