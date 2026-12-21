# UPD-14 — frontend: keep the carousel off the page it is on

> **SoCC'22 main type:** code · **subtype:** Datatype, validation, exception handling
> **Service:** `frontend` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, then measured by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-21`. Renumbering changes the current candidate id only.

## What this update ships

The recommendation service already excludes the products it is asked about, but it returns more
candidates than the carousel shows and a slate built before this page loaded can still contain them.
This update compares the ids normalised, so a carousel does not recommend the very product the
shopper is looking at because one side had different casing or a stray space.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-14.patch` (1 file, +14 / −1).

## Where the defect sits

**At the point where a previously unchecked cast is first used as an array.**

```ts
const { productIds = [] } = query;
...
RecommendationsGateway.listRecommendations(sessionId as string, productIds as string[])
```

Next.js gives `query.productIds` as a **string** when the request carries one value and an array
when it carries several. The load generator sends one — `params = {"productIds": [product]}`
serialises to `?productIds=OLJCESPC7Z` — so it is a string on every request, always.

`as string[]` has been a lie in this file since before the update. Nothing had used it: the value
was passed straight through to the gateway, where a string is as good as an array. The first line
that actually treats it as an array is the first line to find out.

```ts
const onPage = (productIds as string[]).map(id => id.trim().toUpperCase());
```

The defect is the combination of the unchecked cast and the new `.map` call: the latter is where
the false array assumption becomes observable.

## What it produced

| | control | injected |
|---|---:|---:|
| `TypeError: e.map is not a function` (frontend) | **0** | **58** |
| `/api/recommendations` served per minute | 9.8 | **1.0** |
| `/api/recommendations` 5xx per minute | 0.0 | **7.3** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-14          0.0    11.6    11.6    11.6    11.6   pass:err     pass:err
```

### The signature is minified, and the validation literal is not the runtime signature

The build renames `productIds` to `e`, so the error reads `e.map is not a function` and no signature
can name the variable. `is not a function` is what survives, together with
`.next/server/chunks/[root-of-the-server]` stack frames.

The patch also carries a `RecommendationSlateEmpty` error for a slate with nothing left in it. It
fires **zero** times, because the `.map` throws first. That literal was used only to verify the
historical payload reached the image; it is not claimed as the observed fault signature.

## Provenance

The failure mode was verified offline in a real Node before the patch was built — `q.map` on a
string against `arr.map` on an array — and the load generator's own task was read to confirm it
sends one id rather than assuming it. It then passed `git apply --check`, a real image build, an
anchor grep that also fails correctly against the unpatched image, injection into both sites, and a
control window that held zero of the signature.

An initial attempt used a stale image because `ensure_loaded` compared tags rather than image ids;
that attempt is not qualification evidence. The retained authoring result comes from the correctly
loaded payload and the observed `.map` signature.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-14.patch`](UPD-14.patch) to the
pinned source revision named above and building the `frontend` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `frontend` → `RecommendationSlateEmpty`.

Each recorded literal was present in the patched image and absent from the baseline image.

Historical qualification used stock traffic in one fixed 300-second control window and one fixed
300-second treatment window. The observed effect and applicable qualification basis are reported
above. Renumbering did not rebuild or re-measure the unchanged patch.

This is evidence for the historical source pin only. It is not a current-`main` rebuild or live
validation, and it is not benchmark certification.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and each patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The documented deployed-input predicate was checked before authoring; the target signature was absent from the paired control window. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 11.6 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Thin pass with a +1.6/min measured margin. |
| Change realism | The payload normalizes and filters ids on the real recommendation page path; the escaped defect comes from an existing query-shape mismatch. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
