# UPD-23 — frontend: a release stamp read from an environment nobody set

> **SoCC'22 main type:** configuration · **subtype:** Configuration sync
> **Service:** `frontend` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-40`. Renumbering changes the current candidate id only.

## What this update ships

The authored update is intended to expose an image release identifier on each request span so a
served request can be associated with its deployment. This patch contains the frontend reader; the
deployment-side value that reader expects is the missing half of the change.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-23.patch` (1 file, +5).

## Where the defect sits

**The code that reads the value shipped; the deployment that sets it did not.**

```ts
const RELEASE_ID = process.env.STOREFRONT_RELEASE_ID as string;
…
span.setAttribute('service.release', RELEASE_ID.trim());
```

The `as string` is the whole failure in miniature — it tells the compiler the value is present
without making it so. `STOREFRONT_RELEASE_ID` is in no manifest, so `RELEASE_ID` is `undefined` and
`.trim()` throws.

It sits in `InstrumentationMiddleware`, which wraps **every** API route the storefront has, and it
runs before the handler. So this is not a broken feature; it is the storefront, and the line that
breaks it has nothing to do with any of the things that stop working.

## What it produced

| | control | injected |
|---|---:|---:|
| `TypeError: Cannot read … of undefined (reading 'trim')` (frontend) | **0** | **566** |
| frontend log lines | 0 | 1698 |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-23          0.0   113.2   113.2   113.2   113.2   pass:err     pass:err
```

Identical at every layer — a thrown `TypeError` in Next.js is one line. The measured 113.2 events
per minute is close to the whole offered frontend load, consistent with the middleware failing each
observed API request before its handler runs.

**Downstream trace volume collapses.** The window-wide counts fall because the middleware prevents
normal handler fan-out, not because the downstream services themselves fail:

```
payment          2976 -> 0        product-reviews   775 -> 12
cart             1167 -> 420      product-catalog   540 -> 4
recommendation    370 -> 2        checkout          186 -> 2
ad                170 -> 0
```

Ad and payment reach zero in this summary; product-reviews, product-catalog, recommendation, and
checkout retain small residual counts, while cart retains more traffic. The evidence supports an
upstream short circuit and broad downstream silence, not a claim that every backend emitted zero
rows or failed. A method that treats silence alone as failure can therefore rank idle downstream
services above the mutated frontend.

**The signature says nothing.** `Cannot read properties of undefined (reading 'trim')` names no
release, no variable and no route. Nothing in the error connects it to a missing environment
variable, which is what the diagnosis has to arrive at.

[`UPD-43`](UPD-43.md) now produces the exact same service/signature pair from a missing request
header in this same middleware. Distinguishing the two requires evidence outside the error text.

## Provenance

A repository search found no manifest that supplied `STOREFRONT_RELEASE_ID`, and the treatment
signature confirmed that the measured deployment did not supply it. The predicted rate was the
whole frontend request load, about 110 a minute on the corrected rate card; the run produced 113.2.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-23.patch`](UPD-23.patch) to the
pinned source revision named above and building the `frontend` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `frontend` → `service.release`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 113.2 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +103.2/min in this window. |
| Change realism | The payload reads a release id at the real middleware boundary, but no authoring-source manifest or client supplies the modeled value. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
