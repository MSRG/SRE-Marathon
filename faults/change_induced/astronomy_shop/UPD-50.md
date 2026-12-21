# UPD-50 — cart: URI-only Valkey parsing lands before the address gains a scheme

> **SoCC'22 main type:** configuration · **subtype:** Configuration change
> **Service:** `cart` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-80`. Renumbering changes the current candidate id only.

## What this update ships

Cart spans gain the Valkey host used by each operation. The helper accepts only a `redis://` URI,
while deployment still supplies the existing host-and-port form.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-50.patch` (1 file, +13).

## Where the defect sits

**The reader changes the configuration grammar before the stored value changes.**

```csharp
var address = Environment.GetEnvironmentVariable("VALKEY_ADDR") ?? "";
if (!address.StartsWith("redis://", StringComparison.Ordinal))
{
    throw new InvalidOperationException("VALKEY_ADDR has no redis URI scheme");
}
return new Uri(address).Host;
```

`AddItem`, `GetCart`, and `EmptyCart` all call the helper before their store-operation `try` block.
Both live cart deployments set `VALKEY_ADDR=valkey-cart:6379`, so every non-retiring invocation on
those three methods throws before Valkey is contacted.

## What it produced

| | control | injected |
|---|---:|---:|
| distinct `GetCart` spans | **123** | — |
| distinct `AddItem` spans | **70** | — |
| distinct `EmptyCart` spans | **19** | — |
| patched-pod configuration failures | **0** | **169** |
| direct frontend / checkout-wrapped failures | **0 / 0** | **140 / 29** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-50          0.0   202.8   202.8   101.4    67.6   pass:err     pass:err
```

Folding .NET and Node continuation rows reduces 1,014 attributable L0 rows to 507 records. That
still contains both collection paths for cart. L3 keeps the larger cart path rather than summing
them, leaving 169 cart events and 169 frontend events: 338 events in five minutes. No 5xx or
replica-restart evidence was available; the L3 error-event limb is the authoring-qualification evidence.

The frontend split is part of the measured attribution. Direct cart requests rendered 140 errors;
29 checkout attempts wrapped the same cart refusal. The steady treatment traces also lose
`accounting`, `currency`, `email`, `fraud-detection`, `quote`, and `shipping`, because checkout
cannot advance past its cart read. Those services are not shown to be faulty.

## The configuration boundary was checked live

The deployed value was read from both application namespaces before this window. Neither has a URI
scheme, and the exact terminal `System.InvalidOperationException` was absent from all 6,679 control
log rows. The trigger is therefore the observed configuration grammar, not a guessed share of cart
traffic; the control spans establish how often each affected RPC actually ran.

## Provenance

Measured in one fixed five-minute control/treatment pair in historical harvest round `20260828-210340`,
run `UPD-80`. The injection gate reported both sites updated and
ready with zero restarts. The exact terminal signature appeared 169 times on cart stdout in
treatment and zero times in control.


## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-50.patch`](UPD-50.patch),
built the `cart` image, and confirmed that the patch-introduced literal was present there and absent from
baseline: `cart` → `VALKEY_ADDR has no redis URI scheme`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 67.6 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +57.6/min in this window. |
| Change realism | The payload requires URI-form Valkey configuration, while the authoring deployment still supplies the existing host-and-port grammar. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
