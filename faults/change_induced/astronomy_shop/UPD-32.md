# UPD-32 — product-catalog: a lookup budget written in the wrong unit

> **SoCC'22 main type:** code · **subtype:** Flags and constants
> **Service:** `product-catalog` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-54`. Renumbering changes the current candidate id only.

## What this update ships

The authored update is intended to bound each catalog database lookup at five milliseconds. The
deadline mechanism is ordinary; the defect is the unit attached to that intended value.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-32.patch` (1 file, +9 / −1).

## Where the defect sits

**The comment says milliseconds and the constant says microseconds.**

```go
// A catalog lookup that has not answered in five milliseconds is not going to, and holding the
// caller's request open past that helps nobody.
const productLookupBudget = 5 * time.Microsecond
…
ctx, cancel := context.WithTimeout(ctx, productLookupBudget)
```

Five microseconds is not a database round trip; it is barely a function call. Every lookup exceeds
it, on every product, immediately.

Distinct from [`UPD-24`](UPD-24.md), which is also a deadline and is wrong in a different way: there
grpc-js reads an absolute time and was handed a duration. Here the type is right, the API is right,
and the unit is wrong by a factor of a thousand.

## The cause never reaches the log

The patch adds a message naming the budget. It appears **zero** times in the collected telemetry, and
so do the words *deadline* and *budget*. `GetProduct` throws the error away:

```go
found, err := getProductFromDB(ctx, req.Id)
if err != nil {
    msg := fmt.Sprintf("Product Not Found: %s", req.Id)
    return nil, status.Errorf(codes.NotFound, msg)
}
```

Every failure inside that call — a timeout, a dead connection, a scan error — is reported as a
missing product. That is upstream behaviour, not something this patch introduced, and it is what
makes the artifact worth having: **a timeout that presents as missing data.**

## A deliberate signature collision with UPD-27

| | UPD-27 | UPD-32 |
|---|---|---|
| cause | the id is lower-cased before an exact match | the lookup deadline is a thousand times too small |
| signature | `NOT_FOUND: Product Not Found: <id>` | `NOT_FOUND: Product Not Found: <id>` |
| L3 | 74.4/min | 69.2/min |

The two are indistinguishable from the error stream. Telling them apart needs something else in the
bundle — the database is idle under one and busy under the other, and the span durations differ —
which is exactly the discrimination a log-only reader cannot make. This pair deliberately retains
that collision instead of treating the shared text as a unique fault identity.

## What it produced

| | control | injected |
|---|---:|---:|
| `NOT_FOUND: Product Not Found` (frontend) | **0** | **311** |
| `failed to prepare order: failed to get product` (frontend) | **0** | **35** |
| `catalog lookup did not finish inside its budget` (anywhere) | 0 | **0** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-32          0.0    76.2    76.2    69.2    69.2   pass:err     pass:err
```

## Provenance

That five microseconds cannot be met was not in doubt. What was not predicted is that the message
naming it would never be logged, which the run established and the document above now records.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-32.patch`](UPD-32.patch) to the
pinned source revision named above and building the `product-catalog` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `product-catalog` → `catalog lookup did not finish inside its budget`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 69.2 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +59.2/min in this window. |
| Change realism | The payload applies a timeout to the real catalog lookup; the five-millisecond target is authored and the unit error is in its implementation. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
