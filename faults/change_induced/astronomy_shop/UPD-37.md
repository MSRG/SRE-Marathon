# UPD-37 — recommendation: a ranker contract changes before its caller

> **SoCC'22 main type:** code · **subtype:** Code dependency
> **Service:** `recommendation` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-62`. Renumbering changes the current candidate id only.

## What this update ships

The authored ranker update returns each product id with its final model confidence rather than only
the winning ids. The dependency changes its return shape before the existing caller is updated.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-37.patch` (1 file, +11 / −4).

## Where the defect sits

**The dependency changes its return contract before its caller does.**

```python
return [
    {"product_id": product_id, "model_confidence": score}
    for product_id, score, _ in ranked_candidates
]
```

`recommendation_server.py` still names that result `product_ids`. Its next operation is outside the
broad model fallback:

```python
filtered_products = list(set(product_ids) - set(request_product_ids))
```

Each returned product is now a dictionary, and dictionaries cannot be members of a set. The first
old-contract consumer therefore throws at the gRPC boundary:

```
TypeError: unhashable type: 'dict'
```

The ranker call itself succeeds inside the fallback's `try`; the incompatible set operation happens
after that block, so the fallback cannot replace the result with catalogue ids.

## What it produced

| | control | injected |
|---|---:|---:|
| failed recommendation calls | **0** | **46** |
| `unhashable type: 'dict'` (frontend) | **0** | **46** |
| gRPC error record plus final `TypeError` summary (recommendation) | **0** | **92** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-37          0.0    46.0    46.0    27.6    27.6   pass:err     pass:err
```

The treatment has 230 attributable error rows. Folding the indented Python and frontend rendering
leaves three events per failed call: the recommendation gRPC record, its final `TypeError` summary,
and the frontend error. That is 138 events in five minutes. The 5xx and restart limbs supplied no
evidence; authoring qualification rests on the L3 error-event limb.

## Why the catch boundary matters

The incompatible scored return shape reaches a set conversion after the model fallback. The
resulting `TypeError` therefore leaves the gRPC handler instead of being absorbed by the fallback.
The measured 46 failures produced 27.6 L3 events a minute. This placement is part of the fault
principle: deterministic firing is not sufficient when a broad catch boundary converts the same
exception into a successful response.

## Provenance

The baseline caller and patched ranker were exercised together with the deployed product-id shape
before the patch was queued, reproducing the exact `unhashable type: 'dict'` exception. The signature
appeared zero times in the control and 184 raw rows in treatment across the frontend and
recommendation renderings. All 46 calls failed with the predicted signature, and both sites were
restored to `mirage/demo:22814263-recommendation` with zero restarts after the window.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-37.patch`](UPD-37.patch) to the
pinned source revision named above and building the `recommendation` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `recommendation` → `model_confidence`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 27.6 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +17.6/min in this window. |
| Change realism | The payload changes the real ranker return shape before its existing caller migrates; the confidence-bearing result type is authored. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
