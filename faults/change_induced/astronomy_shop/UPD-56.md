# UPD-56 — ad: a protobuf request list is treated as mutable

> **SoCC'22 main type:** code · **subtype:** Code dependency
> **Service:** `ad` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-88`. Renumbering changes the current candidate id only.

## What this update ships

Ad spans gain the name of a default campaign context. The implementation tries to append that
default directly to the repeated-field list returned by the protobuf request.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-56.patch` (1 file, +4).

## Where the defect sits

**Application code assumes the protobuf getter returns a mutable Java list.**

```java
span.setAttribute("app.ads.context.default", "telemetry");
req.getContextKeysList().add("telemetry");
```

The generated message exposes an unmodifiable list view. Its `add` implementation throws
`java.lang.UnsupportedOperationException` before targeted or random campaign selection, so both
request shapes fail.

## What it produced

| | control | injected |
|---|---:|---:|
| distinct control `GetAds` spans | **21** | — |
| exact terminal `UnsupportedOperationException` rows | **0** | **49** |
| frontend `UNKNOWN` errors | **0** | **49** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-56          0.0    49.0    49.0    39.2    29.4   pass:err     pass:err
```

Folding Java and Node continuation rows reduces 245 L0 rows to 196 records. L3 then folds ad's
stdout and OTLP copies: stdout retains 49 terminal exceptions and 49 severe execution records,
while frontend retains 49 caller errors. The result is 147 events in five minutes. No 5xx or
replica-restart evidence was available; the L3 error-event limb is the authoring-qualification evidence.

## Measured runtime-exception exits from `getAds`

The handler catches `StatusRuntimeException` and lets these ordinary runtime exceptions escape:

| artifact | failed calls/min | message content |
|---|---:|---|
| [`UPD-19`](UPD-19.md) | 5.0 | `toIndex = 2`, with no ad context |
| [`UPD-29`](UPD-29.md) | 9.0 | that an array was three elements long |
| [`UPD-31`](UPD-31.md) | 7.0 | that a map returned null, but not the key mismatch |
| [`UPD-53`](UPD-53.md) | 5.8 | index 1 and length 1, but not the scanned field |
| **UPD-56** | **9.8** | only the generic exception class |

The rate is 49 exact failures divided by the fixed five-minute treatment window. The L3 event rate
is higher because Java and the direct caller expose three retained records per failure.

## Provenance

Measured in one fixed five-minute control/treatment pair in historical harvest round `20260828-210340`,
run `UPD-88`. The target exception and generic application-RPC error
were absent from 6,942 control log rows. The injection gate reported both sites updated and ready
with zero restarts. Treatment produced 49 exact `java.lang.UnsupportedOperationException` terminal
rows and 147 attributable L3 events.


## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-56.patch`](UPD-56.patch),
built the `ad` image, and confirmed that the patch-introduced literal was present there and absent from
baseline: `ad` → `app.ads.context.default`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 29.4 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +19.4/min in this window. |
| Change realism | The payload mutates the real protobuf request list; its unmodifiable-list contract is repository-backed. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
