# UPD-29 — ad: a campaign id read from a URL scheme that has not shipped

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `ad` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-49`. Renumbering changes the current candidate id only.

## What this update ships

This authored compatibility scenario models a redirect migration to
`/campaign/<id>/product/<sku>`, with the campaign id recorded on the request span. The reader lands
before the inventory producer adopts that modeled scheme.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-29.patch` (1 file, +7).

## Where the defect sits

**The modeled reader scheme and the existing inventory disagree.**

```java
String campaign = served.getRedirectUrl().split("/")[3];
```

Under the new scheme that index is the campaign. Every ad the service ships is still written the old
way:

```java
.setRedirectUrl("/product/2ZYFJ3GM2N")
```

which splits into three parts — an empty leading segment, `product`, and the sku — so index 3 is one
past the end. The loop runs over `allAds` after the empty-inventory fallback has filled it, so every
response has at least one ad and every request throws.

```
java.lang.ArrayIndexOutOfBoundsException: Index 3 out of bounds for length 3
```

## What it produced

| | control | injected |
|---|---:|---:|
| `ArrayIndexOutOfBoundsException: Index 3 out of bounds for length 3` (ad) | **0** | **45** |
| `Exception while executing runnable` (ad, SEVERE) | **0** | **38** |
| `UNKNOWN: Application error` (frontend) | **0** | **45** |
| ad span error rate (steady state) | 0.0% | **36.2%** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-29          0.0    43.2    44.6    35.6    26.8   pass:err     pass:err
```

## Same-handler exception contrast

This artifact escapes `getAds` through the same gap as the comparison case below: the handler
catches `StatusRuntimeException` and neither exception type.

| | throws | what the message tells the reader |
|---|---|---|
| [`UPD-19`](UPD-19.md) | `IndexOutOfBoundsException: toIndex = 2` | nothing about ads |
| **UPD-29** | `ArrayIndexOutOfBoundsException: Index 3 out of bounds for length 3` | that something was three long |

Both fail at similar rates — 5.0 and 9.0 a minute — and report `UNKNOWN` to the caller. What
separates them is how much the exception says, which is the variable this comparison holds against
a similar request path.

## Provenance

The inventory was read out of `createAdsMap` before the patch was written, so the segment count was
known rather than assumed. The rate was expected to be the whole of `get_ads` because the fallback
guarantees a non-empty list, about 9.6 calls a minute; the run produced 9.0 failures a minute.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-29.patch`](UPD-29.patch) to the
pinned source revision named above and building the `ad` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `ad` → `app.ads.campaign`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 26.8 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +16.8/min in this window. |
| Change realism | The payload consumes `/campaign/<id>/product/<sku>` redirects, while the authoring inventory still emits `/product/<sku>` and no producer migration is included. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
