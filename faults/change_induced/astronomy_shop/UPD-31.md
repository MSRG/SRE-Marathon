# UPD-31 — ad: a campaign priority snapshot keyed in the wrong case

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `ad` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-53`. Renumbering changes the current candidate id only.

## What this update ships

The authored update embeds a campaign-priority snapshot in the ad service and records the selected
category's value on the span. The patch does not read a live or nightly export; `Map.of` is the
complete table shipped in this image.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-31.patch` (1 file, +12 / −1).

## Where the defect sits

**The embedded snapshot uses uppercase keys; the storefront sends lowercase categories.**

```java
private static final Map<String, Integer> CAMPAIGN_PRIORITY = Map.of(
    "BINOCULARS", 3, "TELESCOPES", 5, "ACCESSORIES", 2,
    "ASSEMBLY", 1, "TRAVEL", 4, "BOOKS", 1);
…
int priority = CAMPAIGN_PRIORITY.get(category).intValue();
```

The snapshot covers all six categories and misses every one of them, because `category` arrives as
`binoculars` and the keys are `BINOCULARS`. `Map.get` returns null and unboxing it throws:

```
java.lang.NullPointerException: Cannot invoke "java.lang.Integer.intValue()"
because the return value of "java.util.Map.get(Object)" is null
```

**The table being complete is what makes it hard to see.** Nothing is missing from it. Every
category the storefront can send has an entry, and a reader checking coverage will find full
coverage. The mismatch is in the case, which is not what a missing-key exception invites anyone to
look at.

It fires on the targeted path only — six of the seven categories the load generator draws send a
context key, and the seventh sends none and takes the random path, which never reaches the lookup.

## What it produced

| | control | injected |
|---|---:|---:|
| `NullPointerException: Cannot invoke "java.lang.Integer.intValue()"` (ad) | **0** | **35** |
| `UNKNOWN: Application error` (frontend) | **0** | **35** |
| ad span error rate (steady state) | 0.0% | **21.0%** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-31          0.0    33.2    34.6    27.6    20.8   pass:err     pass:err
```

## Same-handler exception contrast

`getAds` catches `StatusRuntimeException` and nothing else. The measured cases below leave through
that gap at similar call rates while varying what the exception tells the reader:

| | rate | the message says |
|---|---:|---|
| [`UPD-19`](UPD-19.md) | 5.0/min | `toIndex = 2`, nothing about ads |
| [`UPD-29`](UPD-29.md) | 9.0/min | that something was three long |
| **UPD-31** | 7.0/min | that a map returned null, not which key or why |
| [`UPD-53`](UPD-53.md) | 5.8/min | index 1 and length 1, not the scanned request field |
| [`UPD-56`](UPD-56.md) | 9.8/min | only the generic exception class |

## Provenance

The category list was read out of the load generator and the map keys were derived from
`createAdsMap`, so the six-of-seven trigger fraction was established before the build; the run
produced 7.0 failures a minute against `get_ads` at about 9.6.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-31.patch`](UPD-31.patch) to the
pinned source revision named above and building the `ad` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `ad` → `app.ads.campaign_priority`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 20.8 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +10.8/min in this window. |
| Change realism | The payload implements a priority snapshot consumed by the real ad-selection path; campaign values are authored and the casing seam is repository-backed. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
