# UPD-33 — frontend: the whole request on the span, and the request contains itself

> **SoCC'22 main type:** code · **subtype:** Datatype, validation, exception handling
> **Service:** `frontend` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-56`. Renumbering changes the current candidate id only.

## What this update ships

The authored telemetry update attempts to put the complete API request on its span for later
diagnosis. The observable defect comes from serialising a live server object rather than selected
request fields.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-33.patch` (1 file, +3).

## Where the defect sits

**A `NextApiRequest` is not a value.**

```ts
span.setAttribute('http.request.detail', JSON.stringify(request));
```

It holds its `socket`, the socket holds the connection, and the connection refers back to the
request. `JSON.stringify` walks that and refuses:

```
TypeError: Converting circular structure to JSON
```

The intent is sound — the request really is what support needs. What is wrong is treating a live
server object as something serialisable, and nothing in the code says which of its fields closes
the loop.

## What it produced

| | control | injected |
|---|---:|---:|
| `TypeError: Converting circular structure to JSON` (frontend) | **0** | **654** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-33          0.0   130.8   130.8   130.8   130.8   pass:err     pass:err
```

Identical at every layer. The measured 130.8 events per minute is consistent with this middleware
running before every observed API handler in the treatment window.

Eleven services leave the traces — `accounting · ad · checkout · currency · email ·
fraud-detection · product-catalog · product-reviews · quote · recommendation · shipping` — because
the middleware throws before the handler runs and nothing downstream is ever called.

## The middleware control set

`InstrumentationMiddleware` wraps every API route, which makes it the one place where a single line
takes the whole storefront. The measured full-request candidates hold that placement and blast radius
fixed while changing the invalid operation:

| | failure | rate | blast radius |
|---|---|---:|---|
| [`UPD-23`](UPD-23.md) | `TypeError … reading 'trim'` on an unset variable | 113.2/min | eleven services silent |
| **UPD-33** | `TypeError: Converting circular structure to JSON` | 130.8/min | eleven services silent |
| [`UPD-35`](UPD-35.md) | an unversioned route matched as versioned | 110.4/min | eleven services silent |
| [`UPD-38`](UPD-38.md) | an absent language header is split | 116.8/min | eleven services silent |
| [`UPD-43`](UPD-43.md) | an absent client-build header is trimmed | 119.6/min | eleven services silent |
| [`UPD-49`](UPD-49.md) | a bind address is parsed as an absolute URL | 117.8/min | eleven services silent |
| [`UPD-54`](UPD-54.md) | a compatible wildcard media range is rejected | 126.0/min | eleven services silent |
| [`UPD-58`](UPD-58.md) | Fetch-style access is used on Node headers | 133.2/min | eleven services silent |

UPD-23 and UPD-43 are an exact signature collision despite different producer gaps. UPD-23 and
UPD-33 instead share only `TypeError`, contrasting an unshipped configuration with a value that
cannot be serialised.

## Provenance

Static inspection established that a live `NextApiRequest` contains circular server references and
that the middleware runs before the handler. The paired run then measured the resulting request
failure rate and downstream trace disappearance.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-33.patch`](UPD-33.patch) to the
pinned source revision named above and building the `frontend` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `frontend` → `http.request.detail`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 130.8 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +120.8/min in this window. |
| Change realism | The payload serializes the real API request for support diagnostics; the request object's self-reference is repository-backed. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
