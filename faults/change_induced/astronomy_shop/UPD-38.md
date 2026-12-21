# UPD-38 — frontend: locale parsing assumes every client sends a language header

> **SoCC'22 main type:** code · **subtype:** Datatype, validation, exception handling
> **Service:** `frontend` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-63`. Renumbering changes the current candidate id only.

## What this update ships

The authored telemetry update reads a locale region from `Accept-Language` and records it on each
API request span. It assumes both that the optional header exists and that it has a second
hyphen-separated component.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-38.patch` (1 file, +5).

## Where the defect sits

**A TypeScript assertion changes the compiler's belief, not the request.**

```ts
const acceptLanguage = request.headers['accept-language'] as string;
const localeRegion = acceptLanguage.split('-')[1].toUpperCase();
span.setAttribute('http.request.locale.region', localeRegion);
```

The stock load generator uses `requests` and sends no `Accept-Language` header. At runtime the
lookup is therefore `undefined`; `as string` emits no guard, and the first operation throws:

```
TypeError: Cannot read properties of undefined (reading 'split')
```

The code runs in `InstrumentationMiddleware` before every API handler. No route can compensate for
the missing optional header, and no backend is reached.

## What it produced

| | control | injected |
|---|---:|---:|
| predicted `TypeError` events (frontend) | **0** | **584** |
| total frontend log rows | **0** | **1,752** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-38          0.0   116.8   116.8   116.8   116.8   pass:err     pass:err
```

The error-like row is one unindented `TypeError` per failed request, so every counting layer agrees
at 584 events in five minutes. The two additional frontend rows per request are stack rendering and
are not error-like events. The 5xx and replica-restart limbs supplied no evidence; authoring qualification rests
only on the L3 error-event limb.

Eleven downstream services disappear from the treatment trace summary: `accounting`, `ad`,
`checkout`, `currency`, `email`, `fraud-detection`, `product-catalog`, `product-reviews`, `quote`,
`recommendation`, and `shipping`. They are not shown to have failed; the frontend exception simply
prevents calls from reaching them.

## A measured point in the middleware control set

The file and blast radius are held fixed across these measurements while the first invalid
operation changes:

| artifact | invalid operation | L3 |
|---|---|---:|
| [`UPD-23`](UPD-23.md) | trim an unset release variable | 113.2/min |
| [`UPD-33`](UPD-33.md) | serialise a circular request object | 130.8/min |
| [`UPD-35`](UPD-35.md) | index a failed versioned-route match | 110.4/min |
| **UPD-38** | split an absent language header | **116.8/min** |
| [`UPD-43`](UPD-43.md) | trim an absent client-build header | 119.6/min |
| [`UPD-49`](UPD-49.md) | parse a bind address as an absolute URL | 117.8/min |
| [`UPD-54`](UPD-54.md) | reject a compatible wildcard media range | 126.0/min |
| [`UPD-58`](UPD-58.md) | call `get` on a plain header object | 133.2/min |

The similar rates come from the shared full-request placement, not from equivalent root causes.
The error text exposes only the failed JavaScript operation; it does not name the missing header.

## Provenance

Before authoring, a request prepared by the deployed load-generator dependency was inspected: it
contained `User-Agent`, `Accept-Encoding`, `Accept`, and `Connection`, but no `Accept-Language`.
The deployed frontend runtime reproduced the exact exception with that header set. The measured
control contained zero copies of the signature; all 584 treatment copies came from frontend
stdout.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-38.patch`](UPD-38.patch) to the
pinned source revision named above and building the `frontend` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `frontend` → `http.request.locale.region`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 116.8 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +106.8/min in this window. |
| Change realism | The payload reads the real `Accept-Language` boundary; the second-component regional convention is authored. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
