# UPD-73 — ad: personalization sends legacy percent copy through a formatter

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `ad` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-114`. Renumbering changes the current candidate id only.

## What this update ships

Ad copy gains an audience suffix through `String.format`. Both category-selected and random creatives pass through the same personalization helper.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-73.patch` (1 file, +18/-2).

## Where the defect sits

**The new formatter interprets literal percent signs in existing inventory as format directives.**

```java
String text = String.format(ad.getText() + " Recommended for %s.", audience);
```

Four of the seven stock creatives contain literal offers such as `50% off.`. Because the legacy text becomes the format string, characters following `%` are parsed as conversions and can raise `IllegalFormatException`; the three no-percent creatives retain a working path.

## What it produced

| | control | injected |
|---|---:|---:|
| legacy-percent formatting signature rows | **0** | **74** |
| `ad` spans | **318** | **280** |
| attributable strict L3 events | — | **185** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-73          0.0     70.0     74.0     51.8     37.0   pass:err     pass:err   [L0 CAPPED]
```

The strict recount reports 185 attributable L3 events over five minutes, or 37.0
events/min. The L0 total of 350 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only ad and direct frontend-consumer error families.

## Controlled comparison role

This candidate belongs to the ad creative-transformation group. The Java service, stock category traffic, gRPC escape boundary, and frontend propagation path are held fixed while the new ad operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-114`. The target failure signature occurred zero times in
6,933 control log rows and produced 74 raw treatment matches.
The four percentage-bearing and three percentage-free creatives were counted directly in `createAdsMap()` before measurement.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-73.patch`](UPD-73.patch),
built the `ad` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `ad personalization cannot format legacy percent copy`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements audience copy decoration at both real selection paths. It fails because existing inventory was not escaped or passed as a formatter argument. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 37.0 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +27.0 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to ad and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
