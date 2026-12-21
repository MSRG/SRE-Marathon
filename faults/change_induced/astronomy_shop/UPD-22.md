# UPD-22 — product-catalog: match product ids case-insensitively

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `product-catalog` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-39`. Renumbering changes the current candidate id only.

## What this update ships

The proposed update adds case-insensitive compatibility for lowercase product ids. Printed inserts
and a previous storefront are part of the authored scenario, not repository-backed historical
facts. The implementation normalises the request before lookup.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-22.patch` (1 file, +12 / −1).

## Where the defect sits

**Normalising one side of a comparison is not normalising it.**

```go
normalizedID := strings.ToLower(req.Id)
…
found, err := getProductFromDB(ctx, normalizedID)
```

The column was never normalised to match. `catalog.products.id` holds upper-case ids and the query
is `WHERE p.id = $1`, so lowering the argument does not widen the match — it moves it off the only
value that could ever match. Every lookup misses, including the upper-case ones that worked before.

**The message names an id that is in the database.** The error is built from `req.Id`, the id as it
arrived, while the query carried the lowered copy:

```
Product Not Found: 9SIQT8TOJO      88 times
Product Not Found: LS4PSXUNUM      80
Product Not Found: 6E92ZMYYFZ      76
```

Every one of those rows exists. An operator reading the log is told the catalog cannot find a
product they can see in the catalog, and the id in the message is not the id that was searched for.
That gap between the reported key and the used key is the artifact's diagnostic point.

## What it produced

| | control | injected |
|---|---:|---:|
| `NOT_FOUND: Product Not Found` (frontend) | **0** | **335** |
| `failed to prepare order: failed to get product` (frontend) | **0** | **37** |
| frontend error lines in the window | 0 | **372** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-22          0.0    81.8    81.8    74.4    74.4   pass:err     pass:err
```

The measured L3 rate in this window is 74.4/min.

Every one of those lines is the **frontend's**. product-catalog returns `status.Errorf(codes.NotFound, …)`
— a returned status, not a thrown error — and Go's gRPC server does not log one. The usable signal
therefore comes from the caller, and this path carries enough traffic for that signal to clear the
event-rate threshold.

## Provenance

Checked before the patch was written: `catalog.products` stores ids upper case, the query is an
exact match, and Postgres comparison is case-sensitive, so the rewrite could only ever miss. The
rate followed from the corrected share table — about 72 `GetProduct` calls a minute, all of them
failing.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-22.patch`](UPD-22.patch) to the
pinned source revision named above and building the `product-catalog` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `product-catalog` → `Matching product id case-insensitively`.

Each recorded literal was present in the patched image and absent from the baseline image.

Historical qualification used stock traffic in one fixed 300-second control window and one fixed
300-second treatment window. The observed effect and applicable qualification basis are reported
above. Renumbering did not rebuild or re-measure the unchanged patch.

This is evidence for the historical source pin only. It is not a current-`main` rebuild or live
validation, and it is not benchmark certification.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and each patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The documented deployed-input predicate was checked before authoring; the target signature was absent from the paired control window. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 74.4 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +64.4/min in this window. |
| Change realism | The payload implements case-insensitive lookup, while the printed-insert and previous-storefront callers are authored premises rather than repository history. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
