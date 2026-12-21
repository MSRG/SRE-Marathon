# UPD-59 — product-reviews: title parsing lands before descriptions gain delimiters

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `product-reviews` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-95`. Renumbering changes the current candidate id only.

## What this update ships

Review cards begin extracting a short title from the text before rendering the remaining
description. The database backfill that introduces the `<title>:<description>` form has not run.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-59.patch` (1 file, +4/-2).

## Where the defect sits

**The reader adopts a delimited row format before stored descriptions use it.**

```python
title, description = row[1].split(":", 1)
span.set_attribute("app.product_reviews.title", title)
```

The live table has 50 reviews and zero descriptions containing `:`. The distribution matters:
each of the ten products has five reviews and all five lack the delimiter. Every ordinary review
request therefore raises on its first row rather than only for a subset of products.

## What it produced

| | control | injected |
|---|---:|---:|
| distinct control `GetProductReviews` spans | **33** | — |
| exact terminal unpacking `ValueError` rows | **0** | **25** |
| failed RPCs rendered by frontend | **0** | **25** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-59          0.0    20.0    20.0    10.0    10.0   pass:err     pass:err
```

Folding Python and Node continuation rows reduces 100 attributable L0 rows to 50 events. L3 makes
no further reduction because the retained records are stdout-only: one product-reviews gRPC-server
event and one frontend event per failure. **The result is exactly the 10.0/min threshold, with no
margin.** No 5xx or replica-restart evidence was available; the L3 error-event limb is the
authoring-qualification evidence.

The 25 raw terminal `ValueError` rows are not a third counted event. The classifier's
case-insensitive ten-character product-id normalization rewrites `ValueError` to `*`, after which
the terminal row no longer matches `ERRORISH`. The exact raw signature remains registered below.

## The controlled review group

These failures keep the service, stock caller, five-row result shape, and frontend propagation
fixed while changing the incompatible row assumption and what the message reveals:

| artifact | signature | what it gives the reader | L3 |
|---|---|---|---:|
| [`UPD-34`](UPD-34.md) | `list index out of range` | no field, index, or operation | 14.4/min |
| [`UPD-42`](UPD-42.md) | `tuple index out of range` | only the container type | 14.4/min |
| [`UPD-46`](UPD-46.md) | `list index out of range` | exact signature collision with UPD-34 | 10.4/min |
| **UPD-59** | `not enough values to unpack (expected 2, got 1)` | the two widths, but not the field or delimiter | **10.0/min** |

UPD-59 is the group's boundary point: deterministic predicate coverage still yields only the exact
qualification rate because this window observed 25 failures.

## Provenance

Measured in one fixed five-minute control/treatment pair in historical harvest round `20260828-210340`,
run `UPD-95`. The target signature occurred zero times in 5,764
control log rows. A live query grouped by product found ten groups of five reviews, with zero
colon-bearing descriptions in every group. The injection gate reported both sites ready; treatment
produced 25 exact terminal exceptions and 50 attributable L3 events.


## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-59.patch`](UPD-59.patch),
built the `product-reviews` image, and confirmed that the patch-introduced literal was present there and absent from
baseline: `product-reviews` → `app.product_reviews.title`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window, paired with one fixed 300-second control window. The observed effect and
applicable qualification basis are reported above and belong only to that build and window pair.
Renumbering did not rebuild or re-measure the unchanged patch.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and each patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The documented deployed-input predicate was checked before authoring; the target signature was absent from the paired control window. |
| Qualification basis | **Strict L3 error-event limb.** Met exactly at 10.0 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Boundary result with zero measured margin; no robustness claim is made. |
| Change realism | The payload consumes title-delimited review descriptions, while authoring rows contain plain descriptions and no writer or row migration is included. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**, so the exact-boundary result has no demonstrated buffer. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
