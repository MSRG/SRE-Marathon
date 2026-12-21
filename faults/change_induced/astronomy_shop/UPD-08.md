# UPD-08 — product-catalog: page the catalog read path and hold back rows that are not ready to list

> **SoCC'22 main type:** code · **subtype:** Code change or buggy features
> **Service:** `product-catalog` · **Carrier:** image


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-09`. Renumbering changes the current candidate id only.

## What this update ships

The catalog read path used to pull the whole `catalog.products` table into memory on every
`ListProducts` call, and every one of the three query sites repeated the same eight-column `SELECT`
by hand. This update ships three things:

1. **Paged reads.** `ListProducts` reads the catalog one page at a time (page size configurable per
   deployment via `PRODUCT_CATALOG_PAGE_SIZE`, default `100`), so a growing catalog is never
   materialized by a single query. The page size is reported on the `ListProducts` span.
2. **A shared storefront listing rule.** The proposed update treats some catalog rows as staged
   rather than ready to sell: rows outside its configured department set and rows with no listed
   price. Both the column
   list and the listing predicate are lifted into single constants (`productColumns`,
   `listedProductFilter`) so the three query sites cannot drift apart, and the rule is applied by
   **every** storefront read — `ListProducts`, `SearchProducts` and `GetProduct` alike. Applying it
   to `GetProduct` too is deliberate and stated in the README: a product page is a storefront
   surface, so an unlaunched row must not be reachable by a direct link either. An unlisted id is
   reported as `NOT_FOUND`.
3. **Error logging for catalog lookup misses.** `GetProduct` previously logged only on success; the
   miss branch now emits a matching `ERROR` record carrying `app.product.id`.

Base: `opentelemetry-demo` tag `2.2.0`, commit `b74a7bc7`. Patch: `UPD-08.patch` (4 files, 1 new).

## Changes in this patch

| # | File | What it does |
|---|---|---|
| 1 | `src/product-catalog/catalog.go` *(new)* | New paging/listing helpers: `productColumns` (shared column list), `storefrontDepartments` (the department list the storefront navigation shows), `listedProductFilter` (the shared SQL listing predicate — **contains the defect**), `defaultCatalogPageSize`, `catalogPageSize` (`sync.OnceValue` over `PRODUCT_CATALOG_PAGE_SIZE`), `fetchProductPage`. |
| 2 | `src/product-catalog/main.go` — `loadProductsFromDB` | Rewritten from one unbounded `SELECT` into a page loop: fetch a page of listed rows, append, stop on a short page. |
| 3 | `src/product-catalog/main.go` — `searchProductsFromDB` | Builds its `SELECT` from `productColumns` and applies `listedProductFilter` alongside the name/description match. |
| 4 | `src/product-catalog/main.go` — `getProductFromDB` | Builds its `SELECT` from `productColumns` and applies `listedProductFilter` alongside `p.id = $2`. **This is the line that turns the defect into a hard failure** — an unlisted row now returns `sql.ErrNoRows`, which the handler maps to gRPC `NOT_FOUND`. |
| 5 | `src/product-catalog/main.go` — `ListProducts` | New span attribute `app.catalog.page_size` next to the existing `app.products.count`. |
| 6 | `src/product-catalog/main.go` — `GetProduct` | The existing not-found branch gains a `logger.LogAttrs(..., slog.LevelError, ...)` record: body `Product Not Found: <id>`, attributes `app.product.id` and `error`. |
| 7 | `src/product-catalog/Dockerfile` | `COPY` the new source file and build the package (`-o product-catalog .`) instead of the single `main.go` — required, the builder compiled one named file before. |
| 8 | `src/product-catalog/README.md` | New Configuration section (`PRODUCT_CATALOG_PORT`, `PRODUCT_CATALOG_PAGE_SIZE`) and a "Storefront listing rule" section documenting that an unlisted id answers `NOT_FOUND` on every read, direct links included. |

Verification found clean formatting and no new vet findings; the two `non-constant format string`
findings in `GetProduct` were already present on the untouched tree. The product-catalog image built
successfully. The built service was exercised over gRPC against PostgreSQL 17.6 seeded from
`src/postgresql/init.sql`; the measured per-id result is recorded under *Trigger condition*, and the
`ERROR` log record and error span status both reached the OTLP collector.

## Where the defect is

**`src/product-catalog/catalog.go` → `listedProductFilter`**, the department half of the predicate:

```go
const listedProductFilter = "p.categories = ANY(string_to_array($1, ',')) " +
	"AND (p.price_units > 0 OR p.price_nanos > 0)"
```

`catalog.products.categories` is a **comma-delimited TEXT column**, not a single value and not a
Postgres array — `'accessories,telescopes'` is one row's whole department list. The predicate
compares that column *as a scalar* against the department set, so it matches only rows that happen
to be filed under exactly one department. Every multi-department row fails the equality and is held
back from the storefront — including, now, from `GetProduct`.

Reading it correctly would need the split on the *other* side of the operator too
(`string_to_array(p.categories, ',') && string_to_array($1, ',')`), which is precisely the shape
the author already used for the parameter.

## Why this is a side effect, not an injection

Nothing is deleted, short-circuited or written to a fixed value; there is no product id, no
threshold and no magic constant anywhere in the diff. Every line is what a real pagination PR looks
like:

* **The wrong half is the one that looks careless, and it is correct.** `pb.Money` splits a price
  into `units` + `nanos`, and `units > 0` alone would have hidden every sub-dollar row — the
  standing footgun of this codebase's `Money` type. The predicate handles it: `(p.price_units > 0
  OR p.price_nanos > 0)` is right, and `HQTGWGPNH4` at `$0.99` lists correctly because of it. A
  reviewer who checks the predicate for the obvious `Money` mistake finds the author already
  thought about it, and moves on with more confidence in the rest of the line, not less.
* **The department list is complete and correct.** All seven departments present in the seed data
  are in `storefrontDepartments`, in alphabetical order. "Is anything missing from the list?" — the
  natural review question — answers *no*. The defect is not in the data, it is in the operator.
* **The author demonstrably knows about comma-delimited lists** — `string_to_array($1, ',')` is
  right there in the same expression. Splitting one side and not the other is a one-call omission
  inside an expression that reads as considered.
* **The placement in SQL is the defensible choice, and it is the reason the bug reaches
  `GetProduct` at all.** The filter genuinely has to run before `LIMIT`/`OFFSET`: filtering a page
  in Go after fetching it hands back short pages and breaks the paging arithmetic. Once the
  predicate is a SQL constant, sharing it across the three query sites is the stated goal of the
  refactor — "the three query sites cannot drift apart" — so applying it to the single-row lookup
  is consistency, not an extra step.
* **Applying the rule to `GetProduct` is a product decision, not a bug.** Not leaking an unlaunched
  row via a guessable direct link is a normal pre-launch requirement; it is written down in the
  README and it is the behaviour the PR advertises. The bug is only in *which* rows the rule holds
  back.
* **The new `ERROR` log is ordinary observability.** The handler logged the hit and not the miss;
  the patch makes them symmetric.
* **It is invisible in any single-department fixture.** A test catalog where each product has one
  department passes every assertion. The rule only misfires against data that uses the column the
  way the schema allows.

## Trigger condition

Data-triggered, per product id, deterministic — measured against the built image talking to a real
PostgreSQL 17.6 seeded with `src/postgresql/init.sql`:

| Product id | `categories` | `GetProduct` on the updated pod |
|---|---|---|
| `0PUK6V6EV0` | `accessories,telescopes` | **`NOT_FOUND: Product Not Found: 0PUK6V6EV0`** |
| `1YMWWN1N4O` | `telescopes,travel` | **`NOT_FOUND`** |
| `6E92ZMYYFZ` | `accessories,telescopes` | **`NOT_FOUND`** |
| `9SIQT8TOJO` | `accessories,telescopes,assembly` | **`NOT_FOUND`** |
| `LS4PSXUNUM` | `accessories,flashlights` | **`NOT_FOUND`** |
| `2ZYFJ3GM2N` | `binoculars` | `OK` |
| `66VCHSJNUP` | `telescopes` | `OK` |
| `HQTGWGPNH4` | `books` | `OK` (price `$0.99` — the price half of the rule is correct) |
| `L9ECAV7KIM` | `accessories` | `OK` |
| `OLJCESPC7Z` | `telescopes` | `OK` |

**Five of the ten catalog rows — 50 % — are unreachable on the updated pod.** `ListProducts`
returns 5 products instead of 10 (`app.products.count` = 5); `SearchProducts` for `telescope`
returns 3 instead of 5.

Reach into the load generator's action mix: `browse_product` (weight 10 of 32) draws uniformly from
a hard-coded list of all ten ids and calls `GET /api/products/<id>` → `GetProduct`, so **half of
those requests fail**. `add_to_cart` (weight 2, plus once per `checkout` and 2–4 times per
`checkout_multi`) does the same product fetch before adding, and `checkout` re-fetches every cart
item to price it — so a single-item checkout fails ~50 % of the time and a multi-item checkout
75–94 %. `get_recommendations` is *not* a failure path: `recommendation` reads the truncated
`ListProducts` output, so every id it recommends is one of the five that still resolve.

Only the updated replica is affected; requests routed to a replica on the untouched image return
all ten products and resolve every id, so the storefront flaps between a full and a half catalog
rather than staying broken.

## Authoring-time telemetry prediction

The table below was written as a pre-run model and still contains estimated volumes. The historical
candidate later passed its legacy paired qualification, but the archive does not retain a modern
source-deduplicated L3 recount for these rows.

The authoring model predicted a non-silent failure with the following channel order:

| # | Predicted failure | Where it would show | Authoring-time estimate (5-min window) |
|---|---|---|---|
| 1 | **Sustained user-visible 5xx** on the product detail endpoint. `frontend`'s `/api/products/<id>` route has no catch — `InstrumentationMiddleware` re-throws, so a `NOT_FOUND` from the catalog becomes an HTTP **500**. | `frontend` HTTP server spans, `app.frontend.requests` counter with `status=500`, and the `frontend` error logs | ~100–200 5xx across the five failing ids, spread evenly over the window rather than clustered at the rollout edge — the five *listed* ids keep returning 200 throughout, which is what separates this from a rolling-update blip |
| 2 | **The updated service logs its own errors, at scale.** `product-catalog` emits one `ERROR` record per miss: body `Product Not Found: <id>`, attributes `app.product.id=<id>` and `error=product not found`, correlated to the failing span by trace id. | `product-catalog` logs, severity `ERROR` | ~100–250 records; well above the 50-per-5-min bar. This is the primary attribution channel: the error names the updated service and the exact ids it refuses |
| 3 | **Checkout fails on affected cart items**, with the product id in the message. `checkout`'s `prepOrderItems` wraps the failure as `failed to get product #"<id>"` and aborts `PlaceOrder`, so `POST /api/checkout` returns **500**. | `checkout` error logs and error spans; `frontend` `/api/checkout` 5xx | ~10–30 failed checkouts; every one of them names a product id that is also in the `product-catalog` error log |
| 4 | **Error spans on the updated pod.** `oteldemo.ProductCatalogService/GetProduct` server spans carry `otel.status_code=ERROR` with status message `Product Not Found: <id>` and a span event of the same text; the caller spans (`frontend`, `checkout`) show matching errors up the chain. | Traces | one per miss; ~50 % of all `GetProduct` spans on that pod |

Supporting (not hard-failure) signals:

| Channel | Expected shape |
|---|---|
| Span attributes | `app.products.count` on `ListProducts` reads **5** on the updated pod and **10** everywhere else, and the halved pool propagates to `app.products.count` / `app.filtered_products.count` on the `recommendation` span. `app.catalog.page_size` exists **only** on the updated pod — a direct fingerprint of which replica runs the new build. `app.product.id` is set on both the failing and the succeeding `GetProduct` spans, so the failing id set is directly enumerable from the traces. |
| Metrics | gRPC server error rate on `product-catalog` rises to roughly half of `GetProduct` calls on the affected pod, and `frontend`'s request counter shows the matching `status=500` population. DB-stats counters are unchanged in character — Postgres is healthy, fast and never sees an error; the rows are simply not selected. |
| Logs (downstream) | `frontend` and `checkout` both log the failure; `checkout`'s message carries the product id verbatim. No downstream service reports a *parse* or *type* error — the bad value here is an absence, and every error text points back at the catalog. |
| Storefront shape | The home grid renders 5 tiles instead of 10, and `SearchProducts` returns a shortened result set. On its own this is the quiet part of the signature; it is corroboration for the 5xx, not the lead. |

**What stays healthy (and is diagnostically useful):** the five listed ids never fail; `ListProducts`
itself always returns `OK`; the cart accepts every product id (it does not validate against the
catalog), so items enter the cart normally and only blow up at checkout; `GetAds`, currency,
shipping, payment, email and the review paths are untouched. The failure is a clean, id-partitioned
split, not a degradation — which is exactly what should make the change attributable rather than
merely visible.

## What an unaware reviewer sees

A tidy pagination PR that de-duplicates three copies of the same `SELECT`, bounds the memory a
growing catalog can consume, adds a documented "don't sell rows that are not launched yet" rule
applied consistently on every read path, and fills in a missing error log. The `Money` footgun is
handled correctly, the department list is complete, `string_to_array` shows the author thinking
about delimited data — and CI is green, because the service's fixtures give every product a single
department.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-08.patch`](UPD-08.patch) to the
pinned source revision named above and building the `product-catalog` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `product-catalog` → `PRODUCT_CATALOG_PAGE_SIZE`.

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
| Qualification basis | **Legacy paired qualification.** Passed the original 5xx/error-record qualification and remained above the error-event bar after record folding. |
| Signal quality | Moderate comparability: the archived collection cannot be reconstructed as the modern source-deduplicated L3 count. |
| Change realism | The payload implements catalog paging and a listability rule on real catalog fields; the storefront listing policy is authored. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
