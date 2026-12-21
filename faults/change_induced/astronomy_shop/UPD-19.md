# UPD-19 — ad: a cap of two against the categories that stock one

> **SoCC'22 main type:** code · **subtype:** Datatype, validation, exception handling
> **Service:** `ad` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-31`. Renumbering changes the current candidate id only.

## What this update ships

The handler concatenates inventory for every context key. The proposed update caps a targeted
response at the same size as the random path.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-19.patch` (1 file, +7).

## Where the defect sits

**The cap is a floor as well as a ceiling.**

```java
if (allAds.size() > MAX_ADS_TO_SERVE) {
  logger.info("Capping targeted ad response to the top " + MAX_ADS_TO_SERVE + " ads");
}
allAds = allAds.subList(0, MAX_ADS_TO_SERVE);
```

`MAX_ADS_TO_SERVE` is two, and `subList(0, 2)` on a list of one throws rather than returning the
one. The guarded log reads as though the size were checked; it is not — only the message is.

The service's inventory is uneven, and the load generator draws categories uniformly from seven:

```
binoculars   1 ad   -> throws        books    0 ads -> falls back to two random ads
telescopes   1 ad   -> throws        (none)   non-targeted -> two random ads
assembly     1 ad   -> throws
travel       1 ad   -> throws
accessories  3 ads  -> capped correctly, which is the branch the change implements successfully
```

Four of seven draws fail; only the over-cap inventory exercises the intended branch successfully.

`IndexOutOfBoundsException` is not a `StatusRuntimeException`, and the handler catches only the
latter, so it escapes the handler entirely and gRPC's own machinery logs it at SEVERE with a stack
trace. The error is reported as `UNKNOWN` to the caller rather than as anything about ads.

## What it produced

| | control | injected |
|---|---:|---:|
| `java.lang.IndexOutOfBoundsException: toIndex` (ad) | **0** | **25** |
| `Exception while executing runnable` (ad, SEVERE) | **0** | **25** |
| `UNKNOWN: Application error` (frontend) | **0** | **25** |
| ad span error rate (steady state) | 0.0% | **20.9%** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-19          0.0    25.0    25.0    20.0    15.0   pass:err     pass:err
```

The layers fall from 25.0 to 15.0 because the Java stack trace is one event rendered across several
lines; L3 is the honest figure.

## Provenance

Both halves were checked before the patch was written. The inventory came from `createAdsMap`, the
draw from the load generator's category list, and the two were compared to get four sevenths. The
rate came from the task weight: `get_ads` is weight 3, about 9.6 calls a minute, so about 5.5
failures a minute — which is what the run produced, 25 in five minutes. A first design keyed on the
two categories with *no* inventory was dropped at this step: it draws 1 in 7, worth about 1.4
failures a minute against a bar of ten.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-19.patch`](UPD-19.patch) to the
pinned source revision named above and building the `ad` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `ad` → `Capping targeted ad response to the top`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 15.0 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Adequate pass with a +5.0/min measured margin. |
| Change realism | The payload caps the real targeted-ad aggregation path using the existing random-response limit; the shared-cap policy is authored. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
