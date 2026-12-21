# UPD-77 — frontend: description preview uses a catalog category as a locale

> **SoCC'22 main type:** code · **subtype:** Datatype, validation, exception handling
> **Service:** `frontend` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-118`. Renumbering changes the current candidate id only.

## What this update ships

The frontend builds a localized 24-word product preview with `Intl.Segmenter` and replaces the full description in list and single-product responses.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-77.patch` (1 file, +21/-5).

## Where the defect sits

**The preview sends the first merchandising category to the locale constructor.**

```ts
const locale = product.categories[0] ?? 'en';
const segmenter = new Intl.Segmenter(locale, { granularity: 'word' });
```

Nine catalog rows begin with values such as `telescopes`, `accessories`, or `binoculars`, which are not structurally valid locale tags. The one `books` value is a syntactically valid five-letter language subtag and preserves a partial working path.

## What it produced

| | control | injected |
|---|---:|---:|
| category-as-locale failure signature rows | **0** | **298** |
| `frontend` spans | **7458** | **6450** |
| attributable strict L3 events | — | **298** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-77          0.0     59.6     59.6     59.6     59.6   pass:err     pass:err
```

The strict recount reports 298 attributable L3 events over five minutes, or 59.6
events/min. The L0 total of 298 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only frontend error families.

## Controlled comparison role

This candidate belongs to the frontend product-decoration group. The catalog gateway, returned `Product` object, frontend error boundary, and stock product traffic are held fixed while the decoration operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-118`. The target failure signature occurred zero times in
6,862 control log rows and produced 298 raw treatment matches.
The first category of all ten deployed rows was checked before the window; nine exercise the exception and `books` preserves the comparison path.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-77.patch`](UPD-77.patch),
built the `frontend` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `catalog description preview cannot use category`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements localized preview generation on real product fields. The defect confuses two existing semantic domains rather than adding a standalone guard. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 59.6 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +49.6 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to frontend error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
