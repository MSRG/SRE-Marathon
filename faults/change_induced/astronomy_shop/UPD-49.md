# UPD-49 — frontend: an origin parser receives a bind-address shorthand

> **SoCC'22 main type:** configuration · **subtype:** Configuration change
> **Service:** `frontend` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-79`. Renumbering changes the current candidate id only.

## What this update ships

Frontend request spans gain the scheme of the configured storefront origin. The implementation
parses `FRONTEND_ADDR` as an absolute URL even though the deployed value is a bind-address
shorthand.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-49.patch` (1 file, +3).

## Where the defect sits

**Application code adopts an absolute-URL contract before deployment configuration does.**

```ts
const frontendOrigin = new URL(process.env.FRONTEND_ADDR as string);
span.setAttribute('http.frontend.origin.scheme', frontendOrigin.protocol);
```

Both live application namespaces set `FRONTEND_ADDR=:8080`. Node's URL parser rejects that value
with `TypeError: Invalid URL` before the route handler runs.

## What it produced

| | control | injected |
|---|---:|---:|
| exact `TypeError: Invalid URL` rows | **0** | **589** |
| business services absent from the steady treatment traces | — | **11** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-49          0.0   235.6   235.6   117.8   117.8   pass:err     pass:err
```

Each failure renders an unindented `TypeError: Invalid URL` record and an indented
`code: 'ERR_INVALID_URL'` continuation. Both match the line classifier, so L0 and L1 count 1,178
rows. Folding the Node rendering leaves 589 events; L3 makes no further reduction because the
events are stdout-only. No 5xx or replica-restart evidence was available. The L3 error-event limb,
not the doubled line rate, is the authoring-qualification evidence.

The steady treatment trace summary loses `accounting`, `ad`, `checkout`, `currency`, `email`,
`fraud-detection`, `product-catalog`, `product-reviews`, `quote`, `recommendation`, and `shipping`.
Those services are not shown to have failed: origin parsing stops the request before a business
handler can call them.

## The configuration boundary was checked live

The two deployed frontend specifications were read before measurement; both carried the literal
value `:8080`. The baseline frontend runtime was then asked to parse that same environment value
and produced the exact treatment signature. This is a code/configuration contract mismatch, not an
inference from a checked-in manifest.

## Provenance

Measured in one fixed five-minute control/treatment pair in historical harvest round `20260828-210340`,
run `UPD-79`. The injection gate reported both sites updated and
ready with zero restarts. The exact signature was absent from 6,884 control log rows and all 589
treatment copies came from frontend stdout.


## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-49.patch`](UPD-49.patch),
built the `frontend` image, and confirmed that the patch-introduced literal was present there and absent from
baseline: `frontend` → `http.frontend.origin.scheme`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 117.8 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +107.8/min in this window. |
| Change realism | The payload consumes an absolute origin at the real API boundary, while the authoring deployment still supplies bind-address shorthand. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
