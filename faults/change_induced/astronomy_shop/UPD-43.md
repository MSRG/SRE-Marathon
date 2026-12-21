# UPD-43 — frontend: a client build header is read before clients send it

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `frontend` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-71`. Renumbering changes the current candidate id only.

## What this update ships

The authored rollout-telemetry update records `x-client-build` on every API span so requests can be
grouped by client release. The reader lands before any stock client produces the modeled header.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-43.patch` (1 file, +3).

## Where the defect sits

**The middleware reads the new request contract before any client sends the header.**

```ts
const clientBuild = (request.headers['x-client-build'] as string).trim();
span.setAttribute('http.request.client.build', clientBuild);
```

The type assertion does not create a header. Stock requests omit it, so `.trim()` runs on
`undefined` before the route handler is entered.

## What it produced

| | control | injected |
|---|---:|---:|
| `TypeError: Cannot read properties of undefined (reading 'trim')` rows | **0** | **598** |
| business services present in control traces but absent in treatment | — | **11** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-43          0.0   119.6   119.6   119.6   119.6   pass:err     pass:err
```

Each failed request contributes one frontend stdout event, so all four counting layers agree at
598 events in five minutes. No 5xx or replica-restart evidence was available; the L3 error-event
limb is the authoring-qualification evidence.

The treatment trace summary has no `accounting`, `ad`, `checkout`, `currency`, `email`,
`fraud-detection`, `product-catalog`, `product-reviews`, `quote`, `recommendation`, or `shipping`.
They are not shown to have failed; the middleware prevents calls from reaching them. `cart` and
`payment` retain residual trace rows, so the measured claim is limited to the eleven services that
actually disappear.

## The exact signature collision

UPD-23 and UPD-43 hold the service, file, middleware placement, blast radius, and raw signature
fixed while changing the missing producer:

| artifact | value read as a string | actual producer gap | L3 |
|---|---|---|---:|
| [`UPD-23`](UPD-23.md) | `STOREFRONT_RELEASE_ID` | deployment environment | 113.2/min |
| **UPD-43** | `x-client-build` | request header | **119.6/min** |

Both emit exactly `TypeError: Cannot read properties of undefined (reading 'trim')` on frontend.
Logs alone cannot distinguish them; deployment configuration versus captured request metadata must.

## Provenance

Measured in one fixed five-minute control/treatment pair in historical harvest round `20260828-185453`,
run `UPD-71`. The control storefront's final 200-series rate was
119.4/min and contained zero copies of the signature. Load-generator and frontend producers were
searched before authoring; neither sets `x-client-build`. All 598 treatment copies came from
frontend stdout.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-43.patch`](UPD-43.patch) to the
pinned source revision named above and building the `frontend` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `frontend` → `http.request.client.build`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 119.6 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +109.6/min in this window. |
| Change realism | The payload consumes `x-client-build` at the real middleware boundary, but no authoring-source stock client produces that header. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
