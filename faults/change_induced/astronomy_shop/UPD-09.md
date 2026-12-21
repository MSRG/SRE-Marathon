# UPD-09 — recommendation: category-diverse rotation over the retrieved candidates

> **SoCC'22 main type:** code · **subtype:** Flags and constants
> **Service:** `recommendation` · **Carrier:** image (module default + `ENV`)


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-10`. Renumbering changes the current candidate id only.

## What this update ships

The existing ranker sorts by score and cuts the slate from the top. The proposed update adds
carousel variety without giving up ranking quality:

1. **A category quota.** At most `RECOMMENDATION_CATEGORY_QUOTA` (default `2`) items from any one
   category may enter the window, so a single category cannot fill the slate.
2. **A rotation window.** The surviving candidates form a window `RECOMMENDATION_ROTATION_SLOTS`
   wide; each request cuts its slate at a different offset and advances it, so repeat views differ.
   A pool smaller than the window cannot be rotated — every offset yields the same items in the
   same order — so that condition is reported rather than silently serving a fixed slate.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-09.patch` (2 files).

> **Revision lineage (historical `UPD-10`).** The original payload was written against the
> pre-two-tower recommender and stopped applying when the fork replaced
> `recommendation_server.py`. Repository revision `1302a78` rewrote it against the two-tower path
> while preserving the defect: a rotation window sized for a pool the retriever no longer
> produces. Current [`UPD-09.patch`](UPD-09.patch) is byte-identical to the final revised payload.
> The 71-line, 14.2/min qualification below belongs to that final service-logger revision; the
> superseded module-logger build remained below the applicable bar.

## Where the defect sits

`RECOMMENDATION_ROTATION_SLOTS` ships as **12**, sized for the retrieval pool the cache-backed
retriever produced. That retriever appended repeats to its own cache on every miss
(`cached_ids + cached_ids[:len(cached_ids) // 4]`), so its pool ran over the catalog size and a
12-wide window was comfortable.

The two-tower retriever returns distinct ids bounded by the catalog. Measured on this substrate the
pool is **10 on every request**, so the window can never be filled and the rotation never happens:
every user sees the same ranking, in the same order, forever — which is the exact thing this update
was written to fix.

Unlike `UPD-06` this defect does not raise; it logs and serves the unrotated ranking. The feature
is silently inert.

## What the historical run recorded

Measured on the two-site cluster, 5-minute windows, both active namespaces:

| | control | injected |
|---|---:|---:|
| `candidate pool too small` (recommendation) | **0** | **71** |
| `/api/recommendations` 5xx per minute | 0.00 | 0.00 |

Firing rate **96%** of requests. The legacy collector recorded **14.2 error lines per minute**
against its then-current bar of 10; that value is not a modern source-deduplicated L3 rate.

### One measurement note worth keeping

The first build of this patch logged through a module logger, `logging.getLogger(__name__)`. The
service attaches its OpenTelemetry log handler to the logger named `main`, so a module logger
reaches stdout and never the OTLP pipeline — half the telemetry, and silently so. Measured that
way the same defect read **42 lines, 8.4 per minute — below the bar**, while firing on 89% of
requests. Wiring the ranker to the service's logger took it to 71 lines at 14.2 per minute with no
change to the defect at all.

| | stdout | otlp | lines/min |
|---|---:|---:|---:|
| module logger | 42 | **0** | 8.4 |
| service logger | 46 | 25 | **14.2** |

A signature's measured rate is a property of the instrumentation as much as of the fault, and a
candidate can fail authoring qualification for a reason that has nothing to do with whether it
breaks anything.

## Why the shape matters

Nothing fails. Pods are healthy, slates are full, no request errors. The harm is that a feature
shipped and does not work — the carousel is as static as it was before the update, and the only
evidence is a log line and the absence of variety.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-09.patch`](UPD-09.patch) to the
pinned source revision named above and building the `recommendation` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `recommendation` → `candidate pool too small`.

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
| Qualification basis | **Legacy error-line limb.** Passed the original error-line threshold; the archive cannot separate stdout and OTLP copies into a modern L3 count. |
| Signal quality | Moderate evidence with limited cross-generation comparability. |
| Change realism | The payload implements category-diverse rotation over the real candidate pool; the rotation-window policy is authored. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
