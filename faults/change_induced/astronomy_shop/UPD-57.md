# UPD-57 — product-catalog: the array decoder lands before the column migration

> **SoCC'22 main type:** code · **subtype:** Code dependency
> **Service:** `product-catalog` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-89`. Renumbering changes the current candidate id only.

## What this update ships

Catalog lookup adopts `lib/pq`'s PostgreSQL-array decoder for product categories. The application
change lands while the live column still stores a comma-delimited scalar string.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-57.patch` (1 file, +7/-6).

## Where the defect sits

**The new dependency contract expects an array wire value from a column that is still `text`.**

```go
var categories pq.StringArray

if err := row.Scan(&id, &name, &description, &picture, &currencyCode,
    &units, &nanos, &categories); err != nil {
    return nil, fmt.Errorf("catalog categories column is not a text array: %w", err)
}
```

A live `information_schema.columns` query reported `catalog.products.categories` as PostgreSQL
`text` (`udt_name=text`). Its ordinary values are not array literals beginning with `{`, so
`pq.StringArray.Scan` returns `pq: unable to parse array; expected '{' at offset 0`.

## What it produced

| | control | injected |
|---|---:|---:|
| distinct control `GetProduct` spans | **376** | — |
| direct frontend scanner errors | **0** | **156** |
| checkout-wrapped lookup errors | **0** | **27** |
| synchronized product-catalog connection timeouts | **0** | **59** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-57          0.0    96.8    96.8    48.4    48.4   pass:err     pass:err
```

The official recount folds 484 frontend rows into 242 L3 events. Of those, 183 are directly tied to
the decoder failure: 156 messages carry the exact scanner error and 27 checkout requests carry the
resulting product-lookup wrapper. Product-catalog returns a Go status without writing a backend log,
so these caller records are the direct evidence.

The remaining 59 L3 events need a narrower claim. One frontend pod emitted all of them in the same
second while connecting to `192.0.2.17:8080`, the `product-catalog` ClusterIP. They occurred only
in treatment and on the affected call path, so the generic recount includes them. Their synchronized
shape does not establish that the array decoder caused the channel stall, however. Excluding that
burst leaves **183 target-specific L3 events, or 36.6/min**. The artifact therefore clears the
10-event/min bar without relying on the ambiguous timeout burst.

No 5xx or replica-restart evidence was available; the target-specific L3 error-event result is the
authoring-qualification evidence.

## Provenance

Measured in one fixed five-minute control/treatment pair in historical harvest round `20260828-210340`,
run `UPD-89`. The target scanner signature occurred zero times in
7,205 control log rows, and the injection gate reported both sites ready. Treatment produced 156
exact direct scanner errors and 27 checkout-wrapped caller events. The raw-data sensitivity check
above separates those 183 attributable events from the 59 one-second connection-timeout events;
both the conservative 36.6/min result and the official L3 48.4/min recount clear the bar.


## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-57.patch`](UPD-57.patch),
built the `product-catalog` image, and confirmed that the patch-introduced literal was present there and absent from
baseline: `product-catalog` → `catalog categories column is not a text array`.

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
| Qualification basis | **Strict L3 error-event limb, target-specific result.** Passed at 36.6 attributable events/min against the 10.0/min authoring threshold. |
| Official recount | 48.4 events/min, including the 59 synchronized timeout events whose causal link to the decoder was not established; this broader count is not used for the quality judgment. |
| Signal quality | Target-specific measured margin of +26.6/min in this window. |
| Change realism | The payload consumes PostgreSQL-array categories, while the authoring schema still stores scalar text and includes no column migration. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
