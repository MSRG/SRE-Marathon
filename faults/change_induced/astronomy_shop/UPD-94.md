# UPD-94 — product-reviews: avatar coloring passes text to a byte-oriented hash API

> **SoCC'22 main type:** code · **subtype:** Code dependency
> **Service:** `product-reviews` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-135`. Renumbering changes the current candidate id only.

## What this update ships

Review cards derive a stable six-digit avatar color from the reviewer handle and append it to the display name.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-94.patch` (1 file, +11/-2).

## Where the defect sits

**The standard-library SHA-256 constructor receives a Python string without encoding it.**

```python
avatar_color = hashlib.sha256(row[0]).hexdigest()[:6]
```

Database usernames are ordinary Python strings. `hashlib.sha256` requires a bytes-like object, so the first returned reviewer raises `TypeError` before a color or response row is created.

## What it produced

| | control | injected |
|---|---:|---:|
| unencoded-handle hash signature rows | **0** | **198** |
| `product-reviews` spans | **234** | **444** |
| attributable strict L3 events | — | **198** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-94          0.0     66.0     66.0     46.2     39.6   pass:err     pass:err   [L0 CAPPED]
```

The strict recount reports 198 attributable L3 events over five minutes, or 39.6
events/min. The L0 total of 330 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only product-reviews and direct frontend-consumer error families.

## Controlled comparison role

This candidate belongs to the review-card transformation group. The Python service, five-row review result, stock caller, and frontend propagation path are held fixed while the new card operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-135`. The target failure signature occurred zero times in
6,520 control log rows and produced 198 raw treatment matches.
The trigger uses the actual string type returned by the database adapter and Python's documented hash input contract.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-94.patch`](UPD-94.patch),
built the `product-reviews` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `review avatar cannot hash unencoded reviewer handle`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements deterministic avatar decoration. The defect is an omitted encoding step at a real dependency boundary. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 39.6 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +29.6 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to product-reviews and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
