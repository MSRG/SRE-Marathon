# UPD-80 — recommendation: deterministic exploration seeds a PRNG with a protobuf container

> **SoCC'22 main type:** code · **subtype:** Code dependency
> **Service:** `recommendation` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-121`. Renumbering changes the current candidate id only.

## What this update ships

The recommendation service adds stable exploration: identical source rows seed the same pseudo-random shuffle while retaining the retrieved product set.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-80.patch` (1 file, +11).

## Where the defect sits

**The seed crosses directly from a protobuf repeated container into Python's `random.Random` API.**

```python
exploration_random = random.Random(request.product_ids)
exploration_random.shuffle(prod_list)
```

`request.product_ids` is a protobuf repeated-scalar container. Python's seeder accepts only `None`, integers, floats, strings, bytes, and byte arrays, so it raises `TypeError` before the shuffle.

## What it produced

| | control | injected |
|---|---:|---:|
| protobuf-seed failure signature rows | **0** | **240** |
| `recommendation` spans | **650** | **336** |
| attributable strict L3 events | — | **240** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-80          0.0     88.0     88.0     56.0     48.0   pass:err     pass:err   [L0 CAPPED]
```

The strict recount reports 240 attributable L3 events over five minutes, or 48.0
events/min. The L0 total of 440 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only recommendation and direct frontend-consumer error families.

## Controlled comparison role

This candidate belongs to the recommendation post-retrieval group. The Python RPC boundary, stock recommendation caller, five-result model cap, and frontend propagation path are held fixed while the new slate operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-121`. The target failure signature occurred zero times in
6,845 control log rows and produced 240 raw treatment matches.
The trigger type is the generated protobuf request container used by the running service, not a hand-built Python list.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-80.patch`](UPD-80.patch),
built the `recommendation` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `recommendation exploration cannot seed shuffle from repeated product field`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements deterministic exploration and a real shuffle. The defect is an unsupported dependency-boundary type passed to the standard library. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 48.0 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +38.0 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to recommendation and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
