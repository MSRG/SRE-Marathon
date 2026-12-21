# UPD-11 — product-reviews: show only reviews that moderation has published

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `product-reviews` · **Carrier:** image (query) + schema (`init.sql`)
> **Origin:** authored through `problems/tools/autopatch`, then measured by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-12`. Renumbering changes the current candidate id only.

## What this update ships

Reviews are user-submitted text rendered straight onto the storefront, with nothing between the
author and the shopper. This update puts moderation in that gap:

1. **A moderation state on every review.** `reviews.productreviews` gains a `moderation_status`
   column. Rows that predate moderation were already live on the storefront, so the migration
   backfills them to `published`, and an index covers `(product_id, moderation_status)`.
2. **A filter on both read paths.** `GetProductReviews` and `GetAverageProductReviewScore` return
   only published reviews — an unpublished review must not move the average score either.
3. **A refusal when the filter cannot be applied.** The proposed moderation contract treats an
   unfiltered read as unsafe, so the service answers `INTERNAL` rather than falling back.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-11.patch` (3 files, +34 / −6).

## Where the defect sits

The migration is in `src/postgresql/init.sql`, and **`init.sql` runs once, when the database is
created.** Every cluster that is already running keeps the old schema, so the column the query names
never appears.

```sql
ALTER TABLE reviews.productreviews
    ADD COLUMN moderation_status VARCHAR(16) NOT NULL DEFAULT 'published';
```

```python
query = ("SELECT username, description, score FROM reviews.productreviews "
         "WHERE product_id= %s AND moderation_status= %s")
```

The SQL and query agree on a freshly created database. The defect is the deployment assumption:
the schema change and the code that depends on it travel together, while an existing database does
not re-run `init.sql`. The fresh-stack test described here is the authored scenario, not a claim
about a named upstream author.

That is verifiable without a cluster, and it was verified both ways before this was measured:

| database | the patched query |
|---|---|
| created from the patched `init.sql` | returns all five reviews, backfilled to `published` |
| created from the unpatched `init.sql` | `column "moderation_status" does not exist` |

The live substrate is the second row. Its `reviews.productreviews` still carries exactly the five
columns `init.sql` created it with five days earlier.

## What it produced

Two-site cluster, five-minute control and treatment windows, both active namespaces. The control
window served **121.4 requests/min with zero failures** — an earlier pair of runs had to be discarded
because another session was injecting configuration faults into the same namespaces, and their
control windows described that rather than a healthy system.

| | control | injected |
|---|---:|---:|
| `moderation filter unavailable` (product-reviews) | **0** | **37** |
| `column "moderation_status" does not exist` (product-reviews) | 0 | 37 |
| `INTERNAL` (frontend) | 0 | 37 |
| `/api/product-reviews/*` served, steady state | 6.4/min | **0.0/min** |
| `/api/product-reviews/*` failed, steady state | 0.0/min | **5.2/min** |

**Every storefront review request observed in the treatment steady state failed.** The 200 series
falls to zero and stays there for the last three minutes of this window; the successes visible at the start are the two-minute lookback
still carrying pre-injection traffic, not requests that got through.

### It clears the hard-failure bar at every counting layer

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-11          0.0    35.6    35.6    28.0    20.4   pass:err     pass:err
```

Against a bar of 10 new error lines per minute. `L2` folds multi-line renderings, `L3` folds the
stdout/OTLP dual collection using the pipeline label, and the margin is still 2x at the strictest
layer. The `5xx/min` column reads zero for every artifact on this substrate: that limb reads
frontend-proxy access logs, which are not emitted here. The 5.2/min above is the per-endpoint
substitute channel, reported because it is measured, not because the bar counts it.

## The same defect is loud on one path and silent on the other

`product-reviews` is reached two ways, and only one of them reports the failure.

The storefront's review panel calls `GetProductReviews`, which refuses and answers `INTERNAL`, and
the frontend turns that into a 500. The AI assistant calls the same database helper as an **LLM
tool**, and that helper has always swallowed its exceptions:

```python
def fetch_product_reviews(product_id):
    try:
        return json.dumps(fetch_product_reviews_from_db(product_id), use_decimal=True)
    except Exception as e:
        return json.dumps({"error": str(e)})
```

That is the fork's own code, untouched by this patch. So the model receives
`{"error": "column \"moderation_status\" does not exist"}` where the reviews should have been,
still holds a working `fetch_product_info` result from `product-catalog`, and answers from that
alone. Paired by trace id in the treatment window, **13 requests whose review tool returned the
database error still had an answer served**, in the voice of a review summary:

> tool: `{"error": "column \"moderation_status\" does not exist …"}`
> answer: *"This lens cleaning kit is highly praised as a versatile and essential tool … Users
> commend its effectiveness"*

`/api/product-ask-ai-assistant/*` served **200** throughout. Nothing in the storefront's own signals
marks those responses as different from any other.

One defect, two failure modes, and what separates them is which call path swallows the exception.
That matters for the corpus because a configuration fault cannot produce the second one — a config
change can only alter a value that existing code already logs about, which is why
`problems/generated_config/README.md` records gray faults as out of the generator's reach. This is
one, and it arrived attached to a loud symptom rather than instead of it.

## Provenance

Authored against the corpus rather than by hand: the five `base_problems/CODE-*` artifacts supplied
the defect concepts and four `update_patches/UPD-*` artifacts supplied the shape. The service was
chosen by measurement rather than by turn — `problems/tools/` reports which services have no update
patch yet, and the storefront's own request counter says which of those the workload actually
drives. It then passed the same gates every artifact does: `git apply --check`, a real image build,
an anchor grep proving the strings reached the built image, injection into both sites, and a control
window that held zero of the signature.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-11.patch`](UPD-11.patch) to the
pinned source revision named above and building the `product-reviews` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `product-reviews` → `moderation filter unavailable`.

Each recorded literal was present in the patched image and absent from the baseline image.

Historical qualification used stock traffic in one fixed 300-second control window and one fixed
300-second treatment window. The observed effect and applicable qualification basis are reported
above. Renumbering did not rebuild or re-measure the unchanged patch.

This is evidence for the historical source pin only. It is not a current-`main` rebuild or live
validation, and it is not benchmark certification.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and each patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The documented deployed-input predicate was checked before authoring; the target signature was absent from the paired control window. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 20.4 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +10.4/min in this window. |
| Change realism | The payload adds moderation schema, query filters, and failure handling; the moderation policy is authored, while the creation-time migration seam is repository-backed. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
