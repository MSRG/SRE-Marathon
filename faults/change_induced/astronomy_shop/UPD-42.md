# UPD-42 — product-reviews: a fourth column is read before the query returns it

> **SoCC'22 main type:** code · **subtype:** Code dependency
> **Service:** `product-reviews` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-70`. Renumbering changes the current candidate id only.

## What this update ships

The authored freshness-audit update records a modeled `reviewed_at` column on the active span for
every returned review. The consumer lands before the query or adapter returns that fourth field.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-42.patch` (1 file, +2).

## Where the defect sits

**The reader adopts the fourth column before the query and adapter do.**

```python
for row in records:
    span.set_attribute("app.product_reviews.reviewed_at", row[3].isoformat())
```

The live query still returns `(username, description, score)`. Index 3 is therefore outside every
row, and the first review aborts each request with `IndexError: tuple index out of range`.

## What it produced

| | control | injected |
|---|---:|---:|
| observed `GetProductReviews` calls | **29** | **37** |
| calls completed by the retiring baseline pod | **29** | **1** |
| patched-pod tuple-index failures | **0** | **36** |
| failed RPCs rendered by frontend | **0** | **36** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-42          0.0    28.8    28.8    14.4    14.4   pass:err     pass:err
```

Folding Python and Node continuation rows reduces 144 attributable L0 rows to 72 events: one
product-reviews gRPC-server event and one frontend event per patched failure. L3 makes no further
reduction because those records are stdout-only. No 5xx or replica-restart evidence was available;
the L3 error-event limb is the authoring-qualification evidence.

There is one additional raw terminal record per failure, but the qualification classifier does not
count it. `analyze.normalize` uses a case-insensitive ten-character alphanumeric pattern to remove
product ids; `IndexError` is exactly ten letters, so it becomes `*` and no longer matches
`ERRORISH`. The raw `IndexError` remains the registered signature, while 14.4/min is the honest
rate produced by the existing classifier.

## The dependency contrast

UPD-41 and UPD-42 run in the same loop over the same three-field rows:

| artifact | premature dependency | failed calls | counted events/call | L3 |
|---|---|---:|---:|---:|
| [`UPD-41`](UPD-41.md) | named-row mapping | 26 | 3 | 15.6/min |
| **UPD-42** | fourth positional column | 36 | 2 | **14.4/min** |

`TypeError` in UPD-41 survives normalization; `IndexError` here does not. The lower rate despite
more failed calls is therefore a tokenizer effect, not evidence that this failure is less severe.

## Provenance

Measured in one fixed five-minute control/treatment pair in historical harvest round `20260828-185453`,
run `UPD-70`. Control contained 29 calls and 145 rendered review
rows: five three-field rows per call. The exact raw `IndexError` was absent from control and
appeared 36 times in treatment.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-42.patch`](UPD-42.patch) to the
pinned source revision named above and building the `product-reviews` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `product-reviews` → `app.product_reviews.reviewed_at`.

The patched workload then received stock traffic during one fixed 300-second treatment window,
paired with one fixed 300-second control window. The observed effect and applicable qualification
basis are reported above. Renumbering did not rebuild or re-measure the unchanged patch.

This record does not provide a current-`main` operational binding. Deployment rollout, recovery,
and current-pin live validation belong to a separate integration change.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and each patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The documented deployed-input predicate was checked before authoring; the target signature was absent from the paired control window. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 14.4 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Adequate pass with a +4.4/min measured margin. |
| Change realism | The payload consumes `reviewed_at` from a fourth row field, while the authoring query, adapter, and schema still expose three fields. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
