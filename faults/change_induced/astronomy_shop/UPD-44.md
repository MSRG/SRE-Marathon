# UPD-44 — cart: a default region is read before deployment supplies it

> **SoCC'22 main type:** configuration · **subtype:** Configuration sync
> **Service:** `cart` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-72`. Renumbering changes the current candidate id only.

## What this update ships

The authored telemetry update records a modeled `CART_DEFAULT_REGION` value on every cart RPC
before store access. The code-side requirement lands without a corresponding Deployment value.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-44.patch` (1 file, +7).

## Where the defect sits

**The code that requires the setting ships before the deployment setting.**

```csharp
private static string GetDefaultRegion() =>
    Environment.GetEnvironmentVariable("CART_DEFAULT_REGION")
    ?? throw new InvalidOperationException("CART_DEFAULT_REGION is not configured");
```

`AddItem`, `GetCart`, and `EmptyCart` call the helper before their existing `try` blocks. No
manifest or application producer defines the variable, so every patched call throws before the
store is reached.

## What it produced

| | control | injected |
|---|---:|---:|
| observed cart RPCs in normal service logs | **351** | — |
| `InvalidOperationException: CART_DEFAULT_REGION is not configured` rows | **0** | **179** |
| direct cart errors rendered by frontend | **0** | **150** |
| checkout-wrapped cart errors rendered by frontend | **0** | **29** |

The control RPCs were 111 `AddItem`, 197 `GetCart`, and 43 `EmptyCart`. Treatment fails before the
normal service log, so the 179 exception records are the measured failed-call count there.

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-44          0.0   214.8   214.8   107.4    71.6   pass:err     pass:err
```

The 1,074 attributable L0 rows fold to 537 records when .NET and Node continuations are removed.
Folding stdout against OTLP leaves one cart event and one frontend event per failed RPC: 358 events
in five minutes. No 5xx or replica-restart evidence was available; the L3 error-event limb is the
authoring-qualification evidence.

## The cart control pair

UPD-39 and UPD-44 hold all three handlers, the caller population, language, and reporting paths
fixed while changing the incompatible input:

| artifact | root cause | failed calls | L2 | L3 |
|---|---|---:|---:|---:|
| [`UPD-39`](UPD-39.md) | callers still send unprefixed ids | 181 | 108.6/min | 72.4/min |
| **UPD-44** | deployment omits a required region variable | 179 | 107.4/min | **71.6/min** |

Both have the same 1.5× L2-to-L3 collection-path fold, so their small rate difference is not a
renderer change. Diagnosis must still distinguish a code-contract rollout from configuration
synchronization.

## Provenance

Measured in one fixed five-minute control/treatment pair in historical harvest round `20260828-185453`,
run `UPD-72`. A repository-wide search before authoring found no
`CART_DEFAULT_REGION` producer. The exact exception was absent from control and appeared 179 times
in treatment, all in cart stdout.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-44.patch`](UPD-44.patch) to the
pinned source revision named above and building the `cart` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `cart` → `CART_DEFAULT_REGION is not configured`.

The patched workload then received stock traffic during one fixed 300-second treatment window,
paired with one fixed 300-second control window. The observed effect and applicable qualification
basis are reported above. Renumbering did not rebuild or re-measure the unchanged patch.

This record does not provide a current-`main` operational binding. Deployment rollout, recovery,
and current-pin live validation belong to a separate integration change.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and each patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The documented deployed-input predicate was checked before authoring; the target signature was absent from the paired control window. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 71.6 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +61.6/min in this window. |
| Change realism | The payload consumes `CART_DEFAULT_REGION` on real cart RPCs, but no authoring-source manifest or application producer supplies it. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
