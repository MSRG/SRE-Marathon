# UPD-41 — product-reviews: a tuple is read as the upgraded row mapping

> **SoCC'22 main type:** code · **subtype:** Code dependency
> **Service:** `product-reviews` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-66`. Renumbering changes the current candidate id only.

## What this update ships

The authored adapter scenario models a move from positional tuples to named rows and changes score
access to a field name. The consumer lands before the database adapter changes its return type.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-41.patch` (1 file, +5/-2).

## Where the defect sits

**The consumer adopts mapping access before the database adapter changes its return type.**

```python
span.set_attribute("app.product_reviews.score.source", "database")
score = row["score"]
```

`fetch_product_reviews_from_db` still returns ordinary three-element tuples. The first review in
each result therefore raises `TypeError: tuple indices must be integers or slices, not str` before
the response can be constructed.

## What it produced

| | control | injected |
|---|---:|---:|
| observed `GetProductReviews` calls | **33** | **32** |
| calls completed by the retiring baseline pod | **33** | **6** |
| patched-pod tuple-access failures | **0** | **26** |
| failed RPCs rendered by frontend | **0** | **26** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-41          0.0    26.0    26.0    15.6    15.6   pass:err     pass:err
```

The 130 attributable L0 rows fold to 78 events when Python and Node continuation lines are
removed. There is no further L3 reduction: the exception records are present only on the stdout
path. Each of the 26 failed calls contributes two product-reviews records (the gRPC server record
and terminal `TypeError`) and one frontend record. No 5xx or replica-restart evidence was
available; the L3 error-event limb is the authoring-qualification evidence.

## The dependency boundary

The control establishes the live adapter shape indirectly but completely: all 33 calls traversed
five returned reviews using `row[0]`, `row[1]`, and `row[2]`. In treatment, six calls in the first
27 seconds were still served by the retiring baseline pod; every later observed call reached the
patched pod and failed at named access. The first attributable errors begin 35 seconds into the
window, so the recount classifies them as sustained rather than rollout churn.

## Provenance

Measured in one fixed five-minute control/treatment pair in historical harvest round `20260828-172419`,
run `UPD-66`. The exact `TypeError` was absent from control and
appeared once as the terminal traceback line for each of 26 patched-pod failures. The registered
service scope is the mutated service and its direct frontend consumer only.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-41.patch`](UPD-41.patch) to the
pinned source revision named above and building the `product-reviews` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `product-reviews` → `app.product_reviews.score.source`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 15.6 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Adequate pass with a +5.6/min measured margin. |
| Change realism | The payload consumes named-row access, while the authoring database adapter still returns positional tuples and no adapter migration is included. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
