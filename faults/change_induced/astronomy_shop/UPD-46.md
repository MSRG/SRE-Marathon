# UPD-46 — product-reviews: the terminal cursor is indexed as a row

> **SoCC'22 main type:** code · **subtype:** Code change or buggy features
> **Service:** `product-reviews` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-75`. Renumbering changes the current candidate id only.

## What this update ships

This authored pagination-audit refactor records the terminal cursor position and iterates through
that bound while building the response.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-46.patch` (1 file, +4/-1).

## Where the defect sits

**A terminal cursor position is not another list element.**

```python
span.set_attribute("app.product_reviews.scan.bound", len(records))
for index in range(len(records) + 1):
    row = records[index]
```

Every observed query returns five reviews. Indices 0 through 4 render normally; index 5 then raises
`IndexError: list index out of range` instead of completing the response.

## What it produced

| | control | injected |
|---|---:|---:|
| observed `GetProductReviews` calls | **33** | **30** |
| rendered review rows | **165** | **150** |
| calls completed by the retiring baseline pod | **33** | **4** |
| patched-pod bound failures | **0** | **26** |
| failed RPCs rendered by frontend | **0** | **26** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-46          0.0    20.8    20.8    10.4    10.4   pass:err     pass:err
```

Folding Python and Node continuation rows reduces 104 attributable L0 rows to 52 events: one
product-reviews gRPC-server event and one frontend event per patched failure. L3 makes no further
reduction because those events are stdout-only. No 5xx or replica-restart evidence was available;
the L3 error-event limb clears the 10.0/min bar by only **0.4/min**.

The raw terminal `IndexError` is not a third counted event. The classifier's case-insensitive
ten-character product-id normalization rewrites `IndexError` to `*`, so it falls outside
`ERRORISH`. The raw line remains the registered signature; 10.4/min is the rate produced by the
existing qualification classifier.

## The exact reviews collision

UPD-34 and UPD-46 produce the same service and raw signature from different list assumptions:

| artifact | list being indexed | invalid index | evidence outside the signature | L3 |
|---|---|---:|---|---:|
| [`UPD-34`](UPD-34.md) | one-token reviewer name | 1 | no review row completes | 14.4/min |
| **UPD-46** | five-row query result | 5 | all five review rows render first | **10.4/min** |

`IndexError: list index out of range` alone cannot distinguish them. The preceding normal review
rows identify this terminal-bound defect; their absence points toward UPD-34's first-row name split.

## Provenance

Measured in one fixed five-minute control/treatment pair in historical harvest round `20260828-185453`,
run `UPD-75`. Control contained exactly five rendered rows for each
of 33 calls. Treatment preserved the five-row pattern for all 30 calls, while the exact raw
`IndexError` appeared only on the 26 calls served by the patched pod.


## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-46.patch`](UPD-46.patch),
built the `product-reviews` image, and confirmed that the patch-introduced literal was present there and absent from
baseline: `product-reviews` → `app.product_reviews.scan.bound`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 10.4 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Thin pass with a +0.4/min measured margin. |
| Change realism | The payload instruments the real review scan; the inclusive terminal-bound defect is in the implementation rather than an external product premise. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
