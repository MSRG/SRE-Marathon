# UPD-83 — frontend: a keyword highlighter calls `matchAll` with a non-global regex

> **SoCC'22 main type:** code · **subtype:** Code dependency
> **Service:** `frontend` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-124`. Renumbering changes the current candidate id only.

## What this update ships

The frontend highlights astronomy keywords in catalog descriptions before returning product responses.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-83.patch` (1 file, +21/-5).

## Where the defect sits

**The highlighter uses JavaScript's all-match API with a regex that lacks the required global flag.**

```ts
product.description.matchAll(/\b(telescope|solar|lens|optical)\b/i)
```

`String.prototype.matchAll` checks the regex flags before scanning the text. A regular expression argument without `g` raises `TypeError` even when the description has no matching keyword.

## What it produced

| | control | injected |
|---|---:|---:|
| non-global matcher failure signature rows | **0** | **305** |
| `frontend` spans | **7404** | **7365** |
| attributable strict L3 events | — | **305** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-83          0.0     61.0     61.0     61.0     61.0   pass:err     pass:err
```

The strict recount reports 305 attributable L3 events over five minutes, or 61.0
events/min. The L0 total of 305 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only frontend error families.

## Controlled comparison role

This candidate belongs to the frontend product-decoration group. The catalog gateway, returned `Product` object, frontend error boundary, and stock product traffic are held fixed while the decoration operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-124`. The target failure signature occurred zero times in
7,544 control log rows and produced 305 raw treatment matches.
The failure follows the runtime API contract and occurs before content-dependent matching; stock descriptions provide the exercised call path.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-83.patch`](UPD-83.patch),
built the `frontend` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `catalog description highlighter cannot scan with a non-global matcher`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements description rewriting on the real response. The defect is a concrete standard-library flag omission, not a fabricated input rejection. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 61.0 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +51.0 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to frontend error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
