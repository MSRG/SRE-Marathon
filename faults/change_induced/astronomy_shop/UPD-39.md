# UPD-39 — cart: tenant-aware ids arrive at the reader before the caller

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `cart` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-64`. Renumbering changes the current candidate id only.

## What this update ships

The authored update models cart owner keys moving to `<tenant>:<user>`. It extracts the tenant from
the protobuf `UserId` field at every cart RPC and records it on the active span so the modeled
migration can be audited.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-39.patch` (1 file, +15).

## Where the defect sits

**The reader enforces the new key before any caller emits it.**

```csharp
private static string GetTenantId(string userId)
{
    var separator = userId.IndexOf(':');
    if (separator < 0)
    {
        throw new FormatException($"cart user id has no tenant prefix: {userId}");
    }
    return userId[..separator];
}
```

`AddItem`, `GetCart`, and `EmptyCart` all call the helper before entering their existing `try`
blocks. The load generator still sends either an empty id or a plain version 1 UUID, so every
observed value lacks `:`. The first telemetry tag therefore throws before the store is reached.

## What it produced

| | control | injected |
|---|---:|---:|
| cart RPC failures | **0** | **181** |
| `System.FormatException: cart user id has no tenant prefix` rows (cart stdout) | **0** | **181** |
| direct cart errors rendered by frontend | **0** | **150** |
| checkout-wrapped cart errors rendered by frontend | **0** | **31** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-39          0.0   217.2   217.2   108.6    72.4   pass:err     pass:err
```

The 1,086 attributable L0 rows first fold to 543 records when .NET continuation lines are removed.
The cart record is then folded across stdout and OTLP, leaving one cart event and one frontend
event per failed RPC: 362 events in five minutes. The frontend split is 150 direct failures and 31
failures wrapped by checkout. No 5xx or replica-restart evidence was available; the L3 error-event
limb is the authoring-qualification evidence.

## The id migration contrast

[`UPD-25`](UPD-25.md) and UPD-39 put a new id rule in front of callers that still mint lowercase
version 1 UUIDs:

| artifact | new rule | handlers reached | L3 |
|---|---|---|---:|
| [`UPD-25`](UPD-25.md) | ids must be random version 4 UUIDs | `AddItem` | 40.2/min |
| **UPD-39** | ids must carry a tenant prefix | all three cart RPCs | **72.4/min** |

The rates are not a pure single-variable comparison because the enforcement coverage differs:
UPD-25 checks only adds, while UPD-39 rejects empty ids and covers all three handlers. They do fix
the service, caller population, old id format, and migration ordering while showing how entry-point
coverage changes the observable failure surface.

## Provenance

Before authoring, an archived clean five-minute control contained 336 cart calls: 110 `AddItem`,
188 `GetCart`, and 38 `EmptyCart`. Every id lacked `:`; 40 were empty and every non-empty id was a
version 1 UUID. The predicted anchor was absent from the measured control and appeared in all 181
cart failures in treatment.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-39.patch`](UPD-39.patch) to the
pinned source revision named above and building the `cart` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `cart` → `cart user id has no tenant prefix`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 72.4 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +62.4/min in this window. |
| Change realism | The payload consumes `<tenant>:<user>` at the real cart boundary, but no authoring-source caller or stored-key migration produces that form. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
