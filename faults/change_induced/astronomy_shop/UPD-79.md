# UPD-79 — ad: a promotion badge reads a regex group before matching

> **SoCC'22 main type:** code · **subtype:** Code change or buggy features
> **Service:** `ad` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-120`. Renumbering changes the current candidate id only.

## What this update ships

Ad creatives gain a `Save <n>%` prefix derived from existing discount copy. Both category and random selection paths use the helper.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-79.patch` (1 file, +21/-2).

## Where the defect sits

**The helper reads capture group one before calling `find()` or `matches()` on the matcher.**

```java
Matcher discountMatcher = Pattern.compile("(\\d+)%").matcher(ad.getText());
String discount = discountMatcher.group(1);
```

Java matchers have no current match immediately after construction. `group(1)` therefore raises `IllegalStateException: No match found` for every selected ad, including the four that actually contain percentage copy.

## What it produced

| | control | injected |
|---|---:|---:|
| premature matcher-group failure signature rows | **0** | **86** |
| `ad` spans | **455** | **202** |
| attributable strict L3 events | — | **216** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-79          0.0     61.6     68.8     60.2     43.2   pass:err     pass:err   [L0 CAPPED]
```

The strict recount reports 216 attributable L3 events over five minutes, or 43.2
events/min. The L0 total of 308 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only ad and direct frontend-consumer error families.

## Controlled comparison role

This candidate belongs to the ad creative-transformation group. The Java service, stock category traffic, gRPC escape boundary, and frontend propagation path are held fixed while the new ad operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-120`. The target failure signature occurred zero times in
7,525 control log rows and produced 86 raw treatment matches.
The operation order was checked against Java's matcher contract and the seven concrete creatives in `createAdsMap()`.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-79.patch`](UPD-79.patch),
built the `ad` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `ad promotion badge cannot read discount before matching copy`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements visible promotion-copy extraction and rewriting. The regression is a local API-order bug at the real creative boundary. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 43.2 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +33.2 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to ad and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
