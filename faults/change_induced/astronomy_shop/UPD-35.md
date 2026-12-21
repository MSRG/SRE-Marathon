# UPD-35 — frontend: a route version read before the routes have one

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `frontend` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-58`. Renumbering changes the current candidate id only.

## What this update ships

The authored compatibility scenario models an API moving under versioned paths and records the
parsed version on every request span. The telemetry reader lands before any current route uses that
modeled prefix.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-35.patch` (1 file, +4).

## Where the defect sits

**The telemetry reader shipped before the routes it reads.**

```ts
const routeVersion = target.match(/^\/api\/v(\d+)\//)![1];
span.setAttribute('http.route.version', routeVersion);
```

Every stock route is still under `/api/...`, not `/api/v1/...`. `match` therefore returns `null`.
The non-null assertion is erased by TypeScript, and indexing the value at runtime throws:

```
TypeError: Cannot read properties of null (reading '1')
```

The line runs in `InstrumentationMiddleware` before the route handler. The feature that was meant
to distinguish two API generations prevents either one from reaching a backend.

## What it produced

| | control | injected |
|---|---:|---:|
| `TypeError: Cannot read properties of null (reading '1')` (frontend) | **0** | **552** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-35          0.0   110.4   110.4   110.4   110.4   pass:err     pass:err
```

One thrown `TypeError` is one event at every counting layer. Eleven downstream services disappear
from the treatment trace summary: `accounting`, `ad`, `checkout`, `currency`, `email`,
`fraud-detection`, `product-catalog`, `product-reviews`, `quote`, `recommendation`, and `shipping`.
They are healthy and idle; the request fails before any of them can be called.

## Loud failures in the same middleware

These measured candidates hold the file and blast radius fixed while changing the cause and message:

| | cause | L3 |
|---|---|---:|
| [`UPD-23`](UPD-23.md) | an unset release variable is trimmed | 113.2/min |
| [`UPD-33`](UPD-33.md) | a circular request is serialised | 130.8/min |
| **UPD-35** | an unversioned route is matched as versioned | 110.4/min |
| [`UPD-38`](UPD-38.md) | an absent language header is split | 116.8/min |
| [`UPD-43`](UPD-43.md) | an absent client-build header is trimmed | 119.6/min |
| [`UPD-49`](UPD-49.md) | a bind address is parsed as an absolute URL | 117.8/min |
| [`UPD-54`](UPD-54.md) | a compatible wildcard media range is rejected | 126.0/min |
| [`UPD-58`](UPD-58.md) | a Fetch method is called on Node headers | 133.2/min |

## Provenance

Every route in the stock load generator was read before the patch was written; all of them use the
unversioned `/api/...` form. The baseline frontend image's own Node runtime reproduced the exception
text before the build. The predicted trigger was the full API request load, about 110 a minute, and
the run produced 110.4 L3 events a minute.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-35.patch`](UPD-35.patch) to the
pinned source revision named above and building the `frontend` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `frontend` → `http.route.version`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 110.4 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +100.4/min in this window. |
| Change realism | The payload consumes a versioned-route prefix at the real middleware boundary, while every authoring-source API route remains unversioned. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
