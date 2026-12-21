# UPD-47 — cart: an inclusive scan indexes past the repeated field

> **SoCC'22 main type:** code · **subtype:** Code change or buggy features
> **Service:** `cart` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-77`. Renumbering changes the current candidate id only.

## What this update ships

This authored cart-scan audit refactor records the item count and walks through that indexed bound
while calculating the total quantity.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-47.patch` (1 file, +3/-2).

## Where the defect sits

**The collection count is not a valid final index.**

```csharp
activity?.SetTag("app.cart.scan.bound", cart.Items.Count);
for (var index = 0; index <= cart.Items.Count; index++)
{
    totalCart += cart.Items[index].Quantity;
}
```

An empty cart fails at index 0; a non-empty cart fails after its last real item. The protobuf
repeated-field indexer raises `System.ArgumentOutOfRangeException` in both cases.

## What it produced

| | control | injected |
|---|---:|---:|
| observed `GetCart` calls | **148** | — |
| `System.ArgumentOutOfRangeException` rows | **0** | **150** |
| direct cart errors rendered by frontend | **0** | **122** |
| checkout-wrapped cart errors rendered by frontend | **0** | **28** |

Among 90 control `GetCart` spans with a recorded item total, 31 were empty and 59 were non-empty.
Both populations satisfy the failing bound. Treatment fails before the normal completion tag, so
the 150 exception records are the measured failed-call count there.

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-47          0.0   180.0   180.0    90.0    60.0   pass:err     pass:err
```

The 900 attributable L0 rows fold to 450 records when .NET and Node continuations are removed.
Folding stdout against OTLP leaves one cart event and one frontend event per failed call: 300 events
in five minutes. No 5xx or replica-restart evidence was available; the L3 error-event limb is the
authoring-qualification evidence.

## The inclusive-bound contrast

UPD-46 and UPD-47 introduce the same `<= count` error in different collection implementations:

| artifact | collection | failed calls | raw exception | L3 |
|---|---|---:|---|---:|
| [`UPD-46`](UPD-46.md) | Python list of five review rows | 26 | `IndexError` | 10.4/min |
| **UPD-47** | C# protobuf repeated cart items | 150 | `ArgumentOutOfRangeException` | **60.0/min** |

The code defect is held conceptually fixed. The observed differences are consistent with service
traffic and language rendering in these single windows; repeated-seed variance was not measured.

## Provenance

Measured in one fixed five-minute control/treatment pair in historical harvest round `20260828-210340`,
run `UPD-77`. The exact raw exception was absent from control and
appeared 150 times in cart treatment stdout. The exception type is taken from telemetry rather than
inferred from the source-level indexing operation.


## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-47.patch`](UPD-47.patch),
built the `cart` image, and confirmed that the patch-introduced literal was present there and absent from
baseline: `cart` → `app.cart.scan.bound`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 60.0 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +50.0/min in this window. |
| Change realism | The payload instruments the real repeated cart field; the inclusive bound is an implementation defect. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
