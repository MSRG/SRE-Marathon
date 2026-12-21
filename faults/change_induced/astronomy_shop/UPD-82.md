# UPD-82 — product-reviews: a star histogram indexes integer buckets with score strings

> **SoCC'22 main type:** code · **subtype:** Datatype, validation, exception handling
> **Service:** `product-reviews` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-123`. Renumbering changes the current candidate id only.

## What this update ships

Review cards gain context showing how many reviews occupy the same rounded star bucket. A five-key histogram is built before descriptions are decorated.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-82.patch` (1 file, +16).

## Where the defect sits

**The first histogram pass uses the serialized score as a key in an integer-keyed dictionary.**

```python
score_histogram = {score: 0 for score in range(1, 6)}
for review in product_reviews.product_reviews:
    score_histogram[review.score] += 1
```

The response schema carries values such as `'4.0'` and `'4.5'` as strings. Neither is equal to an integer key from one through five, so the first lookup raises `KeyError` before the later float conversion can run.

## What it produced

| | control | injected |
|---|---:|---:|
| serialized-score histogram signature rows | **0** | **90** |
| `product-reviews` spans | **219** | **186** |
| attributable strict L3 events | — | **90** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-82          0.0     30.0     30.0     21.0     18.0   pass:err     pass:err
```

The strict recount reports 90 attributable L3 events over five minutes, or 18.0
events/min. The L0 total of 150 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only product-reviews and direct frontend-consumer error families.

## Controlled comparison role

This candidate belongs to the review-card transformation group. The Python service, five-row review result, stock caller, and frontend propagation path are held fixed while the new card operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-123`. The target failure signature occurred zero times in
5,482 control log rows and produced 90 raw treatment matches.
The check followed the live adapter's `str(row[2])` assignment and the five returned rows per product.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-82.patch`](UPD-82.patch),
built the `product-reviews` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `review histogram cannot index numeric buckets with serialized score`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements histogram aggregation and card decoration. The regression is inconsistent key normalization between its two passes. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 18.0 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +8.0 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to product-reviews and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
