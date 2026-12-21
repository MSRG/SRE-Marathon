# UPD-87 — ad: a frequency cap mutates immutable `Map.of` state

> **SoCC'22 main type:** code · **subtype:** Code dependency
> **Service:** `ad` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-128`. Renumbering changes the current candidate id only.

## What this update ships

The ad service adds an in-process audience impression counter and suppresses responses after three impressions. Category and anonymous traffic share the helper.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-87.patch` (1 file, +18).

## Where the defect sits

**The counter is initialized with Java's immutable map factory and then updated with `merge`.**

```java
private static final Map<String, Integer> audienceImpressions = Map.of();
return audienceImpressions.merge(audience, 1, Integer::sum) <= 3;
```

`Map.of()` returns an unmodifiable implementation. The first impression attempts a mutation and raises `UnsupportedOperationException`, so the cap never reaches a count of one.

## What it produced

| | control | injected |
|---|---:|---:|
| immutable-impression-map signature rows | **0** | **96** |
| `ad` spans | **361** | **199** |
| attributable strict L3 events | — | **239** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-87          0.0     75.4     76.4     66.8     47.8   pass:err     pass:err   [L0 CAPPED]
```

The strict recount reports 239 attributable L3 events over five minutes, or 47.8
events/min. The L0 total of 377 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only ad and direct frontend-consumer error families.

## Controlled comparison role

This candidate belongs to the ad creative-transformation group. The Java service, stock category traffic, gRPC escape boundary, and frontend propagation path are held fixed while the new ad operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-128`. The target failure signature occurred zero times in
7,896 control log rows and produced 96 raw treatment matches.
The trigger is the first call to the new helper and does not depend on an estimated traffic threshold or shared replica count.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-87.patch`](UPD-87.patch),
built the `ad` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `ad frequency cap cannot update immutable impression map`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements a stateful frequency cap with both allow and suppress branches. The defect is an immutable-collection dependency choice. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 47.8 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +37.8 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to ad and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
