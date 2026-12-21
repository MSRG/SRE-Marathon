# UPD-27 — frontend: feature flags parsed from an environment nobody sets

> **SoCC'22 main type:** configuration · **subtype:** Configuration sync
> **Service:** `frontend` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-47`. Renumbering changes the current candidate id only.

## What this update ships

The authored update moves storefront switches from source literals to a JSON environment value, so
changing them does not require rebuilding the application. It parses the process value per request;
in a Kubernetes Deployment, changing that environment value still requires a rollout and pod restart.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-27.patch` (1 file, +9).

## Where the defect sits

**The variable that carries the flags is in no manifest.**

```ts
const readStorefrontFeatures = (): Record<string, boolean> =>
  JSON.parse(process.env.STOREFRONT_FEATURES as string);
```

`process.env.STOREFRONT_FEATURES` is `undefined`, and `JSON.parse` stringifies its argument before
parsing, so it is handed the four characters `undefined` and reports that they are not valid JSON.
The `as string` is what lets it compile: it asserts the value is present without making it so.

Parsing per request is what makes this loud rather than fatal. At start-up it would have taken the
process down; here it takes every request on the busiest route the storefront has, and the service
stays up to keep failing.

## What it produced

| | control | injected |
|---|---:|---:|
| `SyntaxError: "undefined" is not valid JSON` (frontend) | **0** | **258** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-27          0.0    51.6    51.6    51.6    51.6   pass:err     pass:err
```

Identical at every layer, as a thrown `SyntaxError` in Next.js is one line.

## The pair it makes with UPD-23

[`UPD-23`](UPD-23.md) has the same root — code reading configuration that was never shipped — and
presents nothing like it:

| | UPD-23 | UPD-27 |
|---|---|---|
| where | `InstrumentationMiddleware`, every route | one route |
| failure | `TypeError … reading 'trim'` | `SyntaxError: "undefined" is not valid JSON` |
| rate | 113.2/min, approximately the offered frontend load | 51.6/min |
| what the backends do | eleven services go silent | unaffected, still serving other routes |

A reader who has diagnosed one will not recognise the other from its symptom, which is the point of
keeping both: the same root cause is worth practising twice when it wears two faces.

## Provenance

A repository search found no manifest that supplied `STOREFRONT_FEATURES`, and the treatment
signature confirmed that the measured deployment did not supply it. The rate was predicted from the
corrected rate card — `/api/products/*` is reached by sixteen weight-units, about 50 requests a
minute — and the run produced 51.6.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-27.patch`](UPD-27.patch) to the
pinned source revision named above and building the `frontend` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `frontend` → `STOREFRONT_FEATURES`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 51.6 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +41.6/min in this window. |
| Change realism | The payload implements environment-driven storefront flags, but no authoring-source manifest supplies `STOREFRONT_FEATURES`. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
