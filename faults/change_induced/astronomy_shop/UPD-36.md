# UPD-36 — product-reviews: a database row that standard JSON cannot carry

> **SoCC'22 main type:** code · **subtype:** Datatype, validation, exception handling
> **Service:** `product-reviews` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-61`. Renumbering changes the current candidate id only.

## What this update ships

The authored moderation-telemetry update records each source review row on the request span before
it is converted into the public response. Its standard-library JSON conversion cannot encode one of
the row's database types.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-36.patch` (1 file, +2).

## Where the defect sits

**The row is not made only of standard JSON types.**

```python
records = fetch_product_reviews_from_db(request_product_id)

for row in records:
    span.set_attribute("app.product_reviews.record", json.dumps(row))
```

`score` is a PostgreSQL `NUMERIC(2,1)` column, and psycopg2 returns it as `Decimal`. The server's
`json` name is Python's standard library module, whose encoder refuses that value:

```
TypeError: Object of type Decimal is not JSON serializable
```

The nearby database module also has a name called `json`, but it is `simplejson` and its existing
export path explicitly enables `use_decimal=True`. The two modules look interchangeable at the call
site and are not.

## What it produced

| | control | injected |
|---|---:|---:|
| failed review calls | **0** | **33** |
| `Object of type Decimal is not JSON serializable` (frontend) | **0** | **33** |
| gRPC error record plus final `TypeError` summary (product-reviews) | **0** | **66** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-36          0.0    39.6    39.6    19.8    19.8   pass:err     pass:err
```

The raw attributable count is 198 rows. After the indented traceback lines fold, its gRPC error
record and unindented final `TypeError` remain separately counted; the frontend adds the third event
per failed call. That leaves 99 events in five minutes. Two unrelated checkout broken-pipe rows were
present in the impact output and are excluded by the registered attribution set before the table
above is computed.

## Same-row fault contrast

The request path and deployed table are fixed across two artifacts; only the operation and the
message change:

| | operation | L3 | what the message reveals |
|---|---|---:|---|
| [`UPD-34`](UPD-34.md) | split a handle as a full name | 14.4/min | only `list index out of range` |
| **UPD-36** | encode the database row as standard JSON | 19.8/min | the unsupported type, not its column |

## Provenance

Both active sites were queried before the patch was written. Every product has five reviews and
every score arrives from the database as `Decimal`; the deployed product-reviews interpreter then
reproduced the exception with a real fetched row. The stock task reached this path 33 times in the
five-minute treatment window, and all 33 failed with the predicted signature.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-36.patch`](UPD-36.patch) to the
pinned source revision named above and building the `product-reviews` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `product-reviews` → `app.product_reviews.record`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 19.8 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Adequate pass with a +9.8/min measured margin. |
| Change realism | The payload records real database rows on spans; the standard JSON encoder's inability to carry PostgreSQL decimals is repository-backed. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
