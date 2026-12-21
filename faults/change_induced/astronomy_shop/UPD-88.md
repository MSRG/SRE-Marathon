# UPD-88 — product-reviews: review preview passes a string width to `textwrap`

> **SoCC'22 main type:** code · **subtype:** Datatype, validation, exception handling
> **Service:** `product-reviews` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-129`. Renumbering changes the current candidate id only.

## What this update ships

Review descriptions are shortened to a fixed card width before logging and response construction.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-88.patch` (1 file, +10/-2).

## Where the defect sits

**The preview width is represented as the string `'80'` rather than an integer.**

```python
preview = textwrap.shorten(row[1], width="80", placeholder="…")
```

`textwrap.shorten` performs numeric width arithmetic. Every stored description is a string, but the incompatible value is the new width argument itself, so the first returned row raises `TypeError` regardless of description length.

## What it produced

| | control | injected |
|---|---:|---:|
| string-width preview signature rows | **0** | **186** |
| `product-reviews` spans | **288** | **294** |
| attributable strict L3 events | — | **186** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-88          0.0     62.0     62.0     43.4     37.2   pass:err     pass:err
```

The strict recount reports 186 attributable L3 events over five minutes, or 37.2
events/min. The L0 total of 310 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only product-reviews and direct frontend-consumer error families.

## Controlled comparison role

This candidate belongs to the review-card transformation group. The Python service, five-row review result, stock caller, and frontend propagation path are held fixed while the new card operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-129`. The target failure signature occurred zero times in
7,516 control log rows and produced 186 raw treatment matches.
The operation was checked against Python's `textwrap` contract and the actual review-row path before measurement.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-88.patch`](UPD-88.patch),
built the `product-reviews` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `review preview cannot apply configured string width`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements review-copy shortening and writes the result into the response. The defect is a concrete configuration-value type error inside that feature. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 37.2 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +27.2 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to product-reviews and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
