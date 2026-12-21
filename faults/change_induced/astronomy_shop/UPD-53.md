# UPD-53 — ad: an inclusive context scan indexes beyond the request

> **SoCC'22 main type:** code · **subtype:** Code change or buggy features
> **Service:** `ad` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-83`. Renumbering changes the current candidate id only.

## What this update ships

Targeted-ad spans gain the configured context scan bound. The accompanying loop changes its upper
bound from exclusive to inclusive and reads one element past the repeated request field.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-53.patch` (1 file, +2/-1).

## Where the defect sits

**The telemetry change and loop edit disagree about whether the count is an index.**

```java
span.setAttribute("app.ads.context.scan.bound", req.getContextKeysCount());
for (int i = 0; i <= req.getContextKeysCount(); i++) {
  Collection<Ad> ads = service.getAdsByCategory(req.getContextKeys(i));
  allAds.addAll(ads);
}
```

Stock targeted requests carry exactly one context key. Their first iteration succeeds and the
second asks protobuf for index 1 in a one-element list. Untargeted requests take the separate random
ad branch and do not enter this loop.

## What it produced

| | control | injected |
|---|---:|---:|
| distinct `GetAds` spans | **42** | — |
| targeted / untargeted control spans | **38 / 4** | — |
| exact terminal `IndexOutOfBoundsException` rows | **0** | **29** |
| frontend `UNKNOWN` errors | **0** | **29** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-53          0.0    28.4    28.6    22.8    17.2   pass:err     pass:err   [L0 CAPPED]
```

L0 reaches the analyser's twelve-kind cap, so L1 is the complete line count. Folding Java and Node
continuations reduces 143 L1 rows to 114 records. L3 then folds the two ad collection paths: ad
stdout retains 29 terminal exceptions and 28 severe execution records, while frontend retains 29
caller errors. The result is 86 events in five minutes. No 5xx or replica-restart evidence was
available; the L3 error-event limb is the authoring-qualification evidence.

## Measured runtime-exception exits from `getAds`

`getAds` catches `StatusRuntimeException` and lets these ordinary runtime exceptions escape. The
handler and caller stay fixed while the message content changes:

| artifact | failed calls/min | message content |
|---|---:|---|
| [`UPD-19`](UPD-19.md) | 5.0 | `toIndex = 2`, with no ad context |
| [`UPD-29`](UPD-29.md) | 9.0 | that an array was three elements long |
| [`UPD-31`](UPD-31.md) | 7.0 | that a map returned null, but not the key mismatch |
| **UPD-53** | **5.8** | index 1 and length 1, but not the scanned field |
| [`UPD-56`](UPD-56.md) | 9.8 | only the generic exception class |

The rate is the 29 exact failures divided by the fixed five-minute treatment window. It is not the
17.2/min L3 event rate, which includes multiple observable records per failed call.

## Provenance

Measured in one fixed five-minute control/treatment pair in historical harvest round `20260828-210340`,
run `UPD-83`. Control span attributes established the 38/4
targeted-to-untargeted split before injection and contained no target signature. The injection gate
reported both sites updated and ready with zero restarts. Treatment produced 29 exact
`java.lang.IndexOutOfBoundsException: Index 1 out of bounds for length 1` terminal rows.


## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-53.patch`](UPD-53.patch),
built the `ad` image, and confirmed that the patch-introduced literal was present there and absent from
baseline: `ad` → `app.ads.context.scan.bound`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window, paired with one fixed 300-second control window. The observed effect and
applicable qualification basis are reported above and belong only to that build and window pair.
Renumbering did not rebuild or re-measure the unchanged patch.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and each patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The documented deployed-input predicate was checked before authoring; the target signature was absent from the paired control window. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 17.2 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Adequate pass with a +7.2/min measured margin. |
| Change realism | The payload instruments the real repeated ad-context field; the inclusive bound is an implementation defect. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
