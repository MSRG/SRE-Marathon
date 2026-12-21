# UPD-51 — product-catalog: reload-interval telemetry assumes an incompatible duration grammar

> **SoCC'22 main type:** configuration · **subtype:** Configuration sync
> **Service:** `product-catalog` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-81`. Renumbering changes the current candidate id only.

## What this update ships

Catalog lookup spans gain a parsed reload-interval attribute. The observability change requires Go
duration syntax. The historical deployment had no `PRODUCT_CATALOG_RELOAD_INTERVAL` entry, while
the checked-in source manifest carries the bare value `10`; neither input satisfies that parser.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-51.patch` (1 file, +9).

## Where the defect sits

**The telemetry parser assumes a grammar that neither measured nor checked-in configuration satisfies.**

```go
reloadInterval, err := time.ParseDuration(os.Getenv("PRODUCT_CATALOG_RELOAD_INTERVAL"))
if err != nil {
    msg := "catalog reload interval is not a Go duration"
    span.SetStatus(otelcodes.Error, msg)
    span.AddEvent(msg)
    return nil, status.Error(codes.FailedPrecondition, msg)
}
```

The environment lookup returns an empty string in both live application namespaces. Parsing fails
before the database lookup, so every patched-pod `GetProduct` returns `FailedPrecondition`.

## What it produced

| | control | injected |
|---|---:|---:|
| distinct product-catalog `GetProduct` spans | **346** | **310** |
| direct frontend reload-interval errors | **0** | **269** |
| checkout-wrapped product lookup errors | **0** | **24** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-51          0.0    63.4    63.4    58.6    58.6   pass:err     pass:err
```

The 24 checkout failures each render an indented `details:` continuation that L0 counts as another
line. Folding it leaves 269 direct frontend events plus 24 checkout-wrapped frontend events, or 293
events in five minutes. L3 makes no further reduction because Go returns the status without writing
a backend log and the caller events are stdout-only. No 5xx or replica-restart evidence was
available; the L3 error-event limb is the authoring-qualification evidence.

## What this run did not measure

The source-tree manifest contains `PRODUCT_CATALOG_RELOAD_INTERVAL="10"`, which also lacks the unit
required by `time.ParseDuration`. The live deployments used for this window contain no such
environment entry, and the batch catalogue applies no override. This measurement therefore proves
the missing-deployment-value sync failure only. It does **not** measure or claim a failure caused by
the checked-in value `10`.

## Provenance

Measured in one fixed five-minute control/treatment pair in historical harvest round `20260828-210340`,
run `UPD-81`. Immediately before injection, both live Deployment
specifications reported the reload variable absent. The target signature occurred zero times in
6,039 control log rows. The injection gate reported both sites updated and ready with zero
restarts; treatment produced 293 attributable L3 caller events.


## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-51.patch`](UPD-51.patch),
built the `product-catalog` image, and confirmed that the patch-introduced literal was present there and absent from
baseline: `product-catalog` → `catalog reload interval is not a Go duration`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 58.6 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +48.6/min in this window. |
| Change realism | The payload adds reload-interval telemetry on the real catalog path. The measured deployment omitted the variable; the authoring source manifest supplies bare `10`, which is also not a Go duration, but that second trigger was not measured. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
