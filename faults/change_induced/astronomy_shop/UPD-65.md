# UPD-65 — product-reviews: review ranking parses decimal score strings as integers

> **SoCC'22 main type:** code · **subtype:** Datatype, validation, exception handling
> **Service:** `product-reviews` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-106`. Renumbering changes the current candidate id only.

## What this update ships

Review cards are sorted by star score before they are returned to the storefront. The sorted list replaces the protobuf repeated field in descending order.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-65.patch` (1 file, +16).

## Where the defect sits

**The ranking key uses integer parsing on a protobuf field that serializes decimal scores as text.**

```python
ranked_reviews = sorted(
    product_reviews.product_reviews,
    key=lambda review: int(review.score),
    reverse=True,
)
```

The database contains values such as `4.5` and `3.5`, and the adapter explicitly assigns `score=str(row[2])`. `int('4.5')` raises before any sorted response can be returned.

## What it produced

| | control | injected |
|---|---:|---:|
| decimal-score ranking failure signature rows | **0** | **204** |
| `product-reviews` spans | **321** | **279** |
| attributable strict L3 events | — | **204** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-65          0.0     61.2     61.2     47.6     40.8   pass:err     pass:err
```

The strict recount reports 204 attributable L3 events over five minutes, or 40.8
events/min. The L0 total of 306 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only product-reviews and direct frontend-consumer error families.

## Controlled comparison role

This candidate belongs to the review-card transformation group. The Python service, five-row review result, stock caller, and frontend propagation path are held fixed while the new card operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-106`. The target failure signature occurred zero times in
6,885 control log rows and produced 204 raw treatment matches.
The predicate was checked against the deployed review rows and the protobuf string assignment before authoring.

An earlier `UPD-106` attempt in round `20260830-132746` overlapped a substrate lease race and was invalid. Its 33.6 L3 reading is discarded. Only this clean 40.8 L3 retest is used.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-65.patch`](UPD-65.patch),
built the `product-reviews` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `review ranking cannot parse decimal score for product`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements score ordering on the real review response. The defect is a concrete integer-versus-decimal-string conversion error, not a new rejection rule. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 40.8 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +30.8 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to product-reviews and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
