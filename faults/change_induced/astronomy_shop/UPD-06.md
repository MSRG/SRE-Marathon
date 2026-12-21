# UPD-06 — recommendation: retrieval widening with a widen-back retry

> **SoCC'22 main type:** configuration · **subtype:** Configuration change
> **Service:** `recommendation` · **Carrier:** image (module default + `ENV`)


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-07`. Renumbering changes the current candidate id only.

## What this update ships

The two-tower retriever is asked for more candidates than the slate needs, so that re-ranking has
something to choose between. That headroom was hard-coded as `top_k = max_responses * 2`. This
update makes it a deployment knob and adds a guard for the case the headroom was meant to cover:

1. **A configurable widening factor.** `RECOMMENDATION_RETRIEVAL_WIDEN` (default `2`) sets how many
   times the slate size the retriever is asked for. Deployments whose ranker reorders aggressively
   want more headroom; deployments that barely reorder are paying for candidates they discard.
2. **A pool floor with a widen-back retry.** Below `RECOMMENDATION_MIN_POOL` candidates the ranker
   cannot do anything useful — the slate is whatever the retriever happened to return first — so
   the service widens once and retries rather than serving it. If the retry still comes up short,
   that is reported rather than passed off as a ranked result.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-06.patch` (2 files).

> **Revision lineage (historical `UPD-07`).** The original payload was written against the
> pre-two-tower recommender and stopped applying when the fork replaced
> `recommendation_server.py`. Repository revision `1302a78` rewrote it against the two-tower path
> while preserving the defect: a threshold measured against a candidate pool that no longer
> exists. Current [`UPD-06.patch`](UPD-06.patch) is byte-identical to that revised payload. The
> qualification below belongs to the revised two-tower build, not to the superseded payload.

## Where the defect sits

`RECOMMENDATION_MIN_POOL` ships as **12**, and the comment beside it says where that came from:
the cache-backed retriever, which "carries repeats and so runs a little over the catalog size".
That was true. The legacy path built its pool as

```python
cached_ids = cached_ids + response_ids
cached_ids = cached_ids + cached_ids[:len(cached_ids) // 4]   # repeats, so > catalog size
```

The two-tower path does not. It returns exactly what the vector store has, which is bounded by the
catalog. **The code changed; the constant did not.**

Measured on this substrate, the two-tower pool is **10 on every request** — `app.products.count`
was 10 in 122 of 122 spans in a healthy window, with no variance. So the floor of 12 can never be
met: the widen-back fires, retries, still returns 10, and the guard raises.

The raise is caught by the pre-existing catch-all around the ML path, which falls back to the
catalog. The user still gets five products. Nothing is personalised any more.

## What the historical run recorded

Measured on the two-site cluster, 5-minute windows, both active namespaces:

| | control | injected |
|---|---:|---:|
| `empty recommendation slate` (recommendation) | **0** | **104** |
| `retrieval widen-back` | 0 | 104 |
| `ML recommendation failed` | 0 | 104 |
| `/api/recommendations` 5xx per minute | 0.00 | **0.00** |

Firing rate **91%** of requests — the missing tenth are requests served by the pre-rollout pods
while the deployment rolls. The legacy collector recorded **41.6 error lines per minute** against
its then-current bar of 10. That value is not a modern source-deduplicated L3 rate.

Span attributes over the injected window make the shape explicit:

| attribute | value |
|---|---|
| `app.recommendation.widened` | `True` × 130 |
| `app.ml_recommendations` | `False` × 130, `True` × 8 |
| `app.products_recommended.count` | `5` × 138 |

**94% of requests fall back to the catalog, and every slate is still full.**

## Why the shape matters

This is *degraded but reachable* — the class the configuration generator has never produced, and
the one an alert-driven agent misses entirely. There is no 5xx, no restart, no failed probe, and
the carousel is full on every page. The only evidence that anything is wrong is that a service
advertising a model is not using one.

Diagnosis has to reach a number: the fix is `RECOMMENDATION_MIN_POOL`, and the reason it is wrong
is that the pool it was measured against no longer exists.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-06.patch`](UPD-06.patch) to the
pinned source revision named above and building the `recommendation` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `recommendation` → `empty recommendation slate`.

Each recorded literal was present in the patched image and absent from the baseline image.

Historical qualification used stock traffic in one fixed 300-second control window and one fixed
300-second treatment window. The observed effect and applicable qualification basis are reported
above. This completed legacy qualification is carried into PR1; renumbering did not rebuild or
re-measure the unchanged qualified revision, and PR1 does not require a second live window.

This is evidence for the historical source pin only. It is not a current-`main` rebuild or live
validation, and it is not benchmark certification.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and each patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The documented deployed-input predicate was checked before authoring; the target signature was absent from the paired control window. |
| Qualification basis | **Legacy paired qualification.** Passed the original 5xx/error-record qualification and remained above the error-event bar after record folding. |
| Signal quality | Moderate comparability: the archived collection cannot be reconstructed as the modern source-deduplicated L3 count. |
| Change realism | The payload implements retrieval widening and a widen-back retry on the real recommendation path; the minimum-pool rule is authored. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
