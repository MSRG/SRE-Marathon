# UPD-28 — recommendation: a row width made configurable and left a string

> **SoCC'22 main type:** code · **subtype:** Datatype, validation, exception handling
> **Service:** `recommendation` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-48`. Renumbering changes the current candidate id only.

## What this update ships

How many products the recommendation row carries was a literal in the source, so changing it took a
release. This update reads it from the environment instead.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-28.patch` (1 file, +2 / −1).

## Where the defect sits

**`os.environ.get` returns a string, and its default was written as one too.**

```python
max_responses = os.environ.get("RECOMMENDATION_ROW_WIDTH", "5")
```

Had the default been the integer `5`, the unset case would still have worked and the fault would
only have appeared once somebody set the variable. Writing the default as `"5"` makes it fail
in the unset deployment as well. The defect is the missing integer conversion at the configuration
boundary, not an explicit fault switch.

`max_responses` then reaches two places, and they fail differently:

```python
top_k = max_responses * 2                     # "5" * 2 == "55", no error at all
num_return = min(max_responses, num_products) # TypeError: '<' not supported between int and str
```

## What it produced

| | control | injected |
|---|---:|---:|
| `ML recommendation failed: '<' not supported…, falling back to catalog` (recommendation) | **0** | **46** |
| `raise error` traceback (recommendation) | **0** | **46** |
| error lines (recommendation) | 0 | **184** |
| frontend error lines | 0 | **46** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-28          0.0    64.4    64.4    46.0    36.8   pass:err     pass:err
```

**The first error the service logs is a reassuring one.** The string reaches the ML branch first,
where a broad `except Exception` catches it, writes

```
ML recommendation failed: '<' not supported between instances of 'int' and 'str', falling back to catalog
```

and does exactly that. A reader who stops there has a service reporting a handled degradation with a
working fallback. The request then dies a few lines later at the `min` outside that `try`, which
nothing catches. So the log opens with the fault being absorbed and closes with it being fatal, and
only the second half is true.

The two observable records come from ordinary use sites of the same malformed value: one exception
is caught by the model fallback and the later one escapes outside that catch boundary.

## Measured twice, by accident

A race between the forge and the harvester over `pending.json` put this artifact back in the queue
after it had been measured, and it was measured again before the race was fixed. The second run is
an unplanned replication of the first:

```
first run    L0 64.4   L3 36.8
second run   L0 60.2   L3 34.4
```

The two observations are about seven percent apart at both layers and have the same verdict and
signature. This supplies one limited same-image replication, not a variance estimate. The figures
above and the qualification decision use the first run; the second is reported separately rather
than pooled with it.

## Provenance

The failure was known before the build from reading the two use sites: string repetition is legal
and silent, and `min` between `str` and `int` is not. The rate followed from the measured service
throughput of about 9.8 calls a minute, and the run produced 9.2 failures a minute.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-28.patch`](UPD-28.patch) to the
pinned source revision named above and building the `recommendation` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `recommendation` → `RECOMMENDATION_ROW_WIDTH`.

The primary qualification used one fixed 300-second treatment window paired with one fixed
300-second control window and produced 36.8 L3 events/min. An accidental second complete pair,
also 300 seconds per window, produced 34.4 L3 events/min. Renumbering did not rebuild or re-measure
the unchanged patch.

This record does not provide a current-`main` operational binding. Deployment rollout, recovery,
and current-pin live validation belong to a separate integration change.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and each patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The documented deployed-input predicate was checked before authoring; the target signature was absent from the paired control window. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 36.8 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +26.8/min in this window. |
| Change realism | The payload makes the real recommendation row width deployment-configurable; the knob and desired width are authored. |
| Measurement breadth | Two 300-second control/treatment pairs exist: the primary qualification at 36.8 L3 events/min and an accidental replication at 34.4. Five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
