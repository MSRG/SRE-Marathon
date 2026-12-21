# UPD-12 — product-catalog: refuse to serve a product the storefront cannot price

> **SoCC'22 main type:** code · **subtype:** Datatype, validation, exception handling
> **Service:** `product-catalog` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, then measured by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-13`. Renumbering changes the current candidate id only.

## What this update ships

The proposed update validates catalog prices before serving them, so an incomplete or non-positive
price is not silently rendered as a sellable value:

1. **A price is a positive amount in a named currency.** Anything else is not a price.
2. **`GetProduct` refuses** rather than serving a product the storefront cannot charge for.
3. **A listing drops what it cannot price** and logs the product id, rather than failing the whole
   catalog because one row is wrong.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-12.patch` (1 file, +35 / −1).

## Where the defect sits

A price is a **two-field decimal** — whole `units` and `nanos`, billionths. The validator reads one
of them.

```go
if price.GetUnits() <= 0 {
    return fmt.Errorf("product %s is not priced at a positive amount", id)
}
```

`if units <= 0` is what "the price must be positive" looks like when you write it, and it is right
for every product priced at a unit or more. The catalog has one product priced below a unit:

```sql
('HQTGWGPNH4', 'The Comet Book', ..., 'USD', 0, 990000000, 'books')
```

$0.99, carried entirely in `nanos`. It is rejected as unpriced, and nothing else is.

The intended policy is plausible, but its implementation is incomplete: it tests only `units` and
ignores `nanos`. The catalog contains exactly one row that distinguishes those representations.

## What it produced

Two-site cluster, five-minute control and treatment windows, both active namespaces, control window
serving 48.3 product requests/min with no failures.

| | control | injected |
|---|---:|---:|
| `refusing to serve an unpriced product` (product-catalog) | **0** | **33** |
| `not priced at a positive amount` (frontend) | 0 | 62 |
| `/api/products/*` 5xx per minute | 0.0 | 1.9 |
| `/api/recommendations` 5xx per minute | 0.0 | 1.8 |
| `/api/checkout` 5xx per minute | 0.0 | 0.1 |

### It clears the bar at every counting layer

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-12          0.0    13.6    13.6    13.2    13.2   pass:err     pass:err
```

Against a bar of 10 new error lines per minute. The `5xx/min` column reads zero for every artifact on
this substrate — that limb reads frontend-proxy access logs, which are not emitted here — so the
figures above come from the per-endpoint substitute channel and are reported because they are
measured, not because the bar counts them.

### One product fails and the store keeps trading

This is the property the artifact exists for. The same defect surfaces on **three endpoints at once**
while all three keep serving:

* `/api/products/*` — the product page for that one book;
* `/api/recommendations` — the carousel, whenever it recommends it;
* `/api/checkout` — an order that contains it.

`/api/products/*` still served 43.4 successful requests/min while failing 1.9. An investigator
reading only the storefront's failure rate sees three unrelated-looking endpoints degrade slightly;
the thing they have in common is one row in a database.

## Provenance

Authored against the corpus rather than by hand, and the service was chosen by measurement:
`product-catalog` answers `GetProduct` more often than any other service answers anything. It passed
`git apply --check`, a real Go build, an anchor grep proving the strings reached the image, injection
into both sites, and a control window that held zero of the signature.

**Measured twice.** The first run cleared the bar on the log channel but collected
`mutated_service_spans: {before: 0, after: 0}` — Jaeger had been wiped ten minutes earlier and the
trace channel was empty, which `qualify.main`'s "updated replica carried no traffic" rule reads. The
numbers above are the second run, where the traces are intact (1514 spans before, 1488 after).


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-12.patch`](UPD-12.patch) to the
pinned source revision named above and building the `product-catalog` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `product-catalog` → `refusing to serve an unpriced product`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 13.2 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Adequate pass with a +3.2/min measured margin. |
| Change realism | The payload validates real catalog price fields before they reach storefront consumers; the fail-closed pricing policy is authored. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
