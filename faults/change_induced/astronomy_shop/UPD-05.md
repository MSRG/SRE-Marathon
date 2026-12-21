# UPD-05 — product-catalog: make the catalog database pool tunable per deployment

> **SoCC'22 main type:** configuration · **subtype:** Misconfiguration issue
> **Service:** `product-catalog` · **Carrier:** Dockerfile `ENV`


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-06`. Renumbering changes the current candidate id only.

## What this update ships

The catalog service opened its Postgres pool with the driver defaults: no ceiling on connections,
no connection recycling, and no bound on how long a query may run. A single slow or stuck query
could therefore hold a request open indefinitely, and a traffic burst could open as many Postgres
connections as there were in-flight RPCs. This update moves those three properties into deployment
configuration — a query budget, a connection ceiling, and a connection lifetime — each read from an
optional environment variable with a built-in default, applied in `initDatabase`, reported on the
start-up log record, and documented in the service README. Base: `opentelemetry-demo` tag `2.2.0`,
commit `b74a7bc7`. Patch: `UPD-05.patch` (5 files, 2 new).

## Changes in this patch

| # | File | What it does |
|---|---|---|
| 1 | `src/product-catalog/config/db.go` *(new)* | New `config` package: `DB` struct (`QueryTimeout`, `MaxOpenConns`, `ConnMaxLifetime`), `LoadDB()`, and the defensive readers `durationEnv` / `intEnv` that fall back to a built-in default when a variable is unset or malformed. `durationEnv` accepts a Go duration (`750ms`, `2s`) **or a bare number, which it reads as milliseconds**. |
| 2 | `src/product-catalog/config/db_test.go` *(new)* | Table-driven tests for both readers and for `LoadDB()`'s defaults, including the bare-number-is-milliseconds case. |
| 3 | `src/product-catalog/main.go` | `initDatabase` loads the config and applies `SetMaxOpenConns` / `SetConnMaxLifetime`; the "Database connection established" log becomes a `LogAttrs` record carrying the effective settings; new helper `withQueryDeadline(ctx)`; `loadProductsFromDB`, `searchProductsFromDB` and `getProductFromDB` each derive their context from it. |
| 4 | `src/product-catalog/Dockerfile` | Adds the `COPY ./src/product-catalog/config/ config/` line the new package needs, and ships a deployment default in the runtime stage: **`ENV PRODUCT_CATALOG_DB_QUERY_TIMEOUT=5`** — *this line carries the defect*. |
| 5 | `src/product-catalog/README.md` | New Configuration section documenting the three variables, their defaults, and the accepted value formats. |

## Where the defect is

`src/product-catalog/Dockerfile`, runtime stage, `ENV PRODUCT_CATALOG_DB_QUERY_TIMEOUT=5`,
consumed by `config.durationEnv` in `src/product-catalog/config/db.go` and applied by
`withQueryDeadline` in `src/product-catalog/main.go`.

The comment above the `ENV` line states a five **second** budget. `time.ParseDuration("5")` fails
(no unit), so the value falls through to the compatibility branch and is read as five
**milliseconds** — a factor of 1000 below the intent, and 600× below the package default of `3s`
that would have applied had the variable never been set at all. Every catalog query on this pod
runs under a 5 ms deadline that also covers pool acquisition and connection dial.

The carrier is Pod-level: the value ships as an image `ENV`, so a replacement bare Pod inherits it
while the deployment's other replicas keep the upstream image. Setting
`PRODUCT_CATALOG_DB_QUERY_TIMEOUT=5s` (or removing the variable) on that container restores the
intended behaviour without a rebuild.

## Why this is a side effect, not an injection

Two bare-number conventions live in this deployment at the same time, and the value crosses between
them. The service's own chart already passes `PRODUCT_CATALOG_RELOAD_INTERVAL: "10"` meaning ten
*seconds*, so "unitless number next to `PRODUCT_CATALOG_*` means seconds" is the local house style
the Dockerfile author followed. The OpenTelemetry SDK variables sitting in the same container
(`OTEL_EXPORTER_OTLP_TIMEOUT` and friends) are specified in *milliseconds*, so "unitless timeout
means milliseconds" is the convention the new parser adopted — and documented, and tested. Both
halves are individually correct and defensible; the defect exists only in the seam between them,
and that seam spans three files (`Dockerfile` → `config/db.go` → `main.go`).

The shape is the classic *defensive default disagreeing with the caller's assumption*, compounded
by *a truth source copied and then drifted*: the README and the package constants say the default
is `3s`, and a reviewer who checks "is there a sane default?" finds one and moves on — without
noticing that the shipped `ENV` overrides it with a value whose unit is decided elsewhere. Nothing
in the diff is wrong on its own line; the compatibility branch in `durationEnv` is exactly the kind
of lenient parsing that gets added so operators are not tripped up by a missing unit suffix.

An amplifier makes it bite rather than merely being tight: the patch caps `MaxOpenConns` but leaves
`MaxIdleConns` at the `database/sql` default of 2 — a routine omission, since most pool-tuning PRs
set the ceiling and not the floor. Connections opened above the idle limit are closed on release
and must be dialled again on the next burst, and that dial happens inside the 5 ms deadline.

## Trigger condition

The deadline covers three things: waiting for a free pooled connection, dialling a new one when the
pool is short, and the query itself. Against a ten-row catalog table, a query on an already-warm
connection completes in well under 5 ms and succeeds normally. The trip happens when a request must
pay for anything beyond that:

- **Cold connection.** With `MaxIdleConns` at 2, any concurrency above two closes connections on
  release; the next request that needs one pays DNS + TCP + Postgres startup and SCRAM
  authentication — tens of milliseconds, always over budget. This is the dominant trigger.
- **Queueing.** Once eight connections are open (`MaxOpenConns` default), further requests wait,
  and the wait is charged to the same 5 ms.
- **Runtime stalls.** The service runs under `GOMEMLIMIT=16MiB` with a 20 Mi container limit; GC
  pauses during a burst push otherwise-warm queries over the line.

So the authoring-time model expected the failure rate to track concurrency on that one pod: near
zero when traffic is serialised and higher during parallel homepage and product-detail traffic.
The estimated **10–40 % of catalog RPCs on the affected replica** was not retained as a measured
artifact-level rate. The historical candidate passed its legacy paired qualification, but the
archive cannot be reconstructed as a modern L3 count. Start-up is unaffected — `initDatabase`'s
`db.Ping()` is deliberately outside the deadline, and the gRPC
health server answers `SERVING` unconditionally, so the Pod goes Ready and stays Ready while
failing a fraction of its requests.

## Authoring-time telemetry prediction

The channel shapes below were predictions from the patched code and deployment settings. They are
not individually measured claims; the retained result is the legacy paired qualification stated
in the quality assessment.

| Channel | Expected shape |
|---|---|
| Traces | Elevated error spans on `product-catalog` server spans from one replica only. `GetProduct` fails with gRPC **`NOT_FOUND`**, status message `Product Not Found: <id>` — the handler maps *every* database error to NotFound, so a timeout is dressed up as a missing product for the highest-volume RPC. `ListProducts` / `SearchProducts` fail with **`INTERNAL`**, message `failed to load products: failed to query products: context deadline exceeded`. The child `otelsql` database spans are the fingerprint: failing ones all terminate at the same ~5 ms boundary, giving a hard latency wall on the error population while successful queries stay sub-millisecond. Callers (`frontend`, `recommendation`) show matching error spans; `recommendation`'s `ListProducts` path is hit hardest. |
| Logs | **Silent — this is the notable one.** None of the three failing paths emits a log record; the `GetProduct` handler logs only on success, so the affected pod's log *volume drops* instead of rising, and no ERROR line appears anywhere for the whole window. The answer is present in exactly one record, written once at container start: `Database connection established` with `db.query.timeout=5ms` and `db.pool.max_open_connections=8`. An operator who only tails logs during the incident sees nothing at all. |
| Metrics | gRPC server error rate rises on the affected pod. The `otelsql` DB-stats metrics registered by `RegisterDBStatsMetrics` change character now that the pool is bounded: open connections plateau at 8, `wait_count` / `wait_duration` become non-zero, and idle-close churn climbs — a connection-churn signature with no matching connection-error signature on the Postgres side. Postgres' own metrics stay healthy: it is not slow, not saturated, and never sees the abandoned queries as failures. No metric carries the word timeout. |
| Span attributes | `app.product.id` is set on every `GetProduct` span, including the failing ones; `app.products.count` / `app.products_search.count` are simply absent on failures because the handler returns early. Nothing records the deadline, the configured budget, or which pod is misconfigured — the attribution to a single replica has to come from resource attributes (`k8s.pod.name` / `host.name`), not from anything the update added. |

The silent channel is **logs**. The gap between "traces show a partial outage" and "logs show
nothing whatsoever" is itself the strongest hint that the failure is not an application error path
but a deadline being enforced under the handlers.

## What an unaware reviewer sees

A tidy, well-tested pool-tuning PR with sane defaults, a documented value format, and a Dockerfile
line whose comment and value agree with each other.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-05.patch`](UPD-05.patch) to the
pinned source revision named above and building the `product-catalog` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `product-catalog` → `PRODUCT_CATALOG_DB_QUERY_TIMEOUT`.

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
| Change realism | The payload implements database-pool configuration consumed by the real query path; the chosen knobs and defaults are not presented as upstream policy. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
