# UPD-02 — ad: per-placement ad slot limits with fill verification

> **SoCC'22 main type:** code · **subtype:** Flags and constants  
> **Service:** `ad` · **Carrier:** image

| field | value |
|---|---|
| id | UPD-02 |
| service | `ad` (Java 21, gRPC) |
| upstream base | `opentelemetry-demo` tag `2.2.0`, commit `b74a7bc7` |
| patch | `faults/change_induced/astronomy_shop/UPD-02.patch` (scoped to `src/ad/`) |
| SoCC'22 subclass | Flags and constants |
| build | **PASS** — the Java sources compiled and the service distribution was assembled with the pinned protobuf input; required dependency artifacts were resolved during the build |
| files touched | `src/ad/src/main/java/oteldemo/AdSlotConfig.java` (new), `src/ad/src/main/java/oteldemo/AdService.java`, `src/ad/README.md` |


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-02`. Renumbering changes the current candidate id only.

## PR title (what the update claims to do)

**feat(ad): configurable per-placement ad slot limits + unfilled-placement check**

## What this update ships

The number of ads a response may carry was a compile-time constant (`MAX_ADS_TO_SERVE = 2`), and
the targeted path ignored it entirely — it returned whatever the inventory map held for the
requested category. The proposed update models inventory as groups of categories and moves slot sizes
into deployment configuration: a new `AdSlotConfig` type with per-group defaults, three optional
environment-variable overrides, and a start-up log line reporting the effective limits.

Because a slot limit can now be *set* per deployment, the update also ships the guardrail that makes
the new knob safe to operate: **placement fill verification**. A slot limit is a cap on how much of
a placement's inventory a response may carry, never a switch that takes the placement off the air —
so a targeted category that holds inventory and still resolves to zero ads is treated as a
deployment error. The service refuses the RPC with `FAILED_PRECONDITION`, logs the placement and the
effective slot configuration, and counts it on a new `app.ads.unfilled_placements` counter, instead
of letting the request fall through to the untargeted fallback and report a targeted delivery that
never happened. Categories the service holds no inventory for (`books`, `flashlights`) are not
placements at all and keep falling back to random ads exactly as before.

Base: `opentelemetry-demo` tag `2.2.0`, commit `b74a7bc7`. Patch: `UPD-02.patch` (3 files, 1 new).

## Changes in this patch

| # | File | What it does |
|---|---|---|
| 1 | `src/ad/src/main/java/oteldemo/AdSlotConfig.java` *(new)* | The configuration type. Reads `AD_MAX_ADS_TO_SERVE`, `AD_SLOT_LIMITS`, `AD_DEFAULT_SLOT_LIMIT`, each through the same defensive `readLimit` / `parseGroupLimits` path — unset or malformed values are logged and fall back to a built-in default rather than failing start-up. Carries the nested `AdGroup` enum that models the commercial grouping of categories (`OPTICS` = Telescopes/Binoculars, limit 2; `ACCESSORIES` = Accessories, limit 3), a static category → group index built by `indexCategories()`, and `DEFAULT_UNGROUPED_SLOT_LIMIT = 0` — ***the group table's spelling plus the index it feeds carry the defect***. |
| 2 | `src/ad/.../AdService.java` — constant → configuration | `MAX_ADS_TO_SERVE = 2` (plus its `@SuppressWarnings("FieldCanBeLocal")`) is replaced by `private static final AdSlotConfig slotConfig = AdSlotConfig.fromEnvironment();`. |
| 3 | `src/ad/.../AdService.java` — `getRandomAds()` | Loop bound and pre-sized `ArrayList` come from `slotConfig.maxAdsToServe()`. Default is still 2, so this path is behaviour-preserving. |
| 4 | `src/ad/.../AdService.java` — `getAdsByCategory()` + `capToSlotLimit()` | The targeted path now honours the slot limit too (it previously returned the whole category bucket, ignoring any cap). New private helper `capToSlotLimit(Collection<Ad>, int)` truncates with `ImmutableList.copyOf(Iterables.limit(...))` — the same Guava idiom the file already uses. The uncapped bucket is kept as `inventory` so the fill check can compare against it. |
| 5 | `src/ad/.../AdService.java` — **new** `verifySlotFilled()` | ***The line that turns the silent path into a hard failure.*** Called at the end of `getAdsByCategory`. Returns immediately when the placement served at least one ad, or when the service holds no inventory for the category. Otherwise it increments `app.ads.unfilled_placements`, logs **two ERROR lines** — the placement that came up empty, then the effective slot configuration and the variable that fixes it — and throws `Status.FAILED_PRECONDITION.withDescription("unfilled ad placement under the configured slot limits (effective limit <n>)").asRuntimeException()`. The pre-existing `catch (StatusRuntimeException e)` in `getAds` picks it up, marks the server span `ERROR`, logs at WARN and calls `responseObserver.onError(e)`. |
| 6 | `src/ad/.../AdService.java` — **new** instrumentation | `LongCounter app.ads.unfilled_placements` ("Counts placements that hold inventory but served no ad") and `AttributeKey<String> app.ads.category`, both declared next to the existing `adRequestsCounter`. Plus span attribute `app.ads.slot_limit` on the `getAdsByCategory` and `getRandomAds` spans, and a start-up info log `Ad service serving with slot limits {OPTICS[Telescopes, Binoculars]=2, ACCESSORIES[Accessories]=3}, default 0, max ads to serve 2` — `AdSlotConfig.toString()` lists each group's member categories so the effective table is readable from the log. |
| 7 | `src/ad/README.md` | New Configuration section for the three variables and for the two groups inventory is booked under, plus the sentence documenting the guardrail: an unfilled placement fails with `FAILED_PRECONDITION` and is counted on `app.ads.unfilled_placements`. |

The `ad` Dockerfile copies `./src/ad/` wholesale, so the new source file needs no `COPY` line.

## Where the defect is

**`AdSlotConfig.AdGroup` (the group table) + `AdSlotConfig.indexCategories()`, consumed by
`AdService.getAdsByCategory` → `capToSlotLimit` → `verifySlotFilled`.**

The group table carries its categories the way the inventory is booked — `"Telescopes"`,
`"Binoculars"`, `"Accessories"`. `indexCategories()` puts those strings into the lookup map
verbatim, while `limitForCategory` normalises the *incoming* category with
`category.toLowerCase(Locale.ROOT)` before the lookup. Only one of the two sides normalises, so
**every** lookup misses: the requested `telescopes` never finds the indexed `Telescopes`.

A miss means "this category is not part of an ad group", which falls through to `defaultSlotLimit`
— `DEFAULT_UNGROUPED_SLOT_LIMIT = 0`, because `AD_DEFAULT_SLOT_LIMIT` is not set in any deployment
manifest. `capToSlotLimit` then truncates every targeted bucket to the empty list, and the *new*
fill check sees a placement that holds inventory but served nothing, and fails the RPC.

Verified against the compiled classes (`AdSlotConfig.fromEnvironment()` + reflective call into
`AdService.capToSlotLimit` / `verifySlotFilled`, no environment variables set):

```
config -> slot limits {OPTICS[Telescopes, Binoculars]=2, ACCESSORIES[Accessories]=3}, default 0, max ads to serve 2

binoculars   inventory=1 limit=0 served=0 -> THROWS FAILED_PRECONDITION: unfilled ad placement under the configured slot limits (effective limit 0)
telescopes   inventory=1 limit=0 served=0 -> THROWS FAILED_PRECONDITION
accessories  inventory=3 limit=0 served=0 -> THROWS FAILED_PRECONDITION
assembly     inventory=1 limit=0 served=0 -> THROWS FAILED_PRECONDITION
travel       inventory=1 limit=0 served=0 -> THROWS FAILED_PRECONDITION
books        inventory=0 limit=0 served=0 -> OK
flashlights  inventory=0 limit=0 served=0 -> OK
```

`AdService.createAdsMap()` holds inventory for exactly five categories — `binoculars`,
`telescopes`, `accessories`, `assembly`, `travel` — and all five are now affected. `books` and
`flashlights` resolving to 0 is *correct* and stays silent: the base repo deliberately keeps `books`
ad-free ("Keep the books category free of ads to ensure the random code branch is tested"), which is
precisely what makes an ungrouped default of 0 look right, and the `inventory == 0` early return in
`verifySlotFilled` keeps that path working. The untargeted path (`contextKeys` empty) never calls
`limitForCategory` at all and still serves `maxAdsToServe = 2` random ads.

### Why this is a side effect, not an injection

- No value is overwritten, no branch deleted, no obviously-wrong line. The defect is the
  *interaction* of four individually reasonable decisions: (a) model inventory as commercial groups
  named the way it is booked, (b) build the category index straight from that table, (c) normalise
  the *request's* category before looking it up, (d) refuse to under-deliver a placement that
  *does* hold inventory. Each half of the (b)/(c) pair reads as correct on its own; only together
  are they wrong, and they sit twenty lines apart in the same file.
- A one-sided case normalisation is the single most common shape of this bug in real code: the
  defensive `toLowerCase` on the lookup is exactly the line that makes a reviewer stop worrying
  about spelling.
- The failure path is the one an engineer would actually want. Without (d), a mis-set slot limit
  silently degrades targeting and bills a campaign for an impression it never got; the check exists
  to make that loud. It is only *wrong* here because the index it consults can never match — and the
  check has no way to know that.
- The zero is a **named, documented constant** (`DEFAULT_UNGROUPED_SLOT_LIMIT`) with an ops story:
  deployments that sell ungrouped inventory set `AD_DEFAULT_SLOT_LIMIT`. It arrives through the same
  `try/catch NumberFormatException → fallback` helper as the perfectly-correct
  `DEFAULT_MAX_ADS_TO_SERVE = 2`; the code is symmetric, only the constants differ.
- The `README.md` written in the same PR documents the groups with the same spelling
  (`optics` (Telescopes, Binoculars)), so the table is internally consistent — the only thing that
  disagrees with it is `createAdsMap()`, in a different method of a different file.
- No `hardcode` / `bug` / `fault` / `inject` / `TODO` / `FIXME` / `XXX` anywhere in the diff
  (word-boundary grep is clean). Naming, Javadoc, 2-space google-java-format, Guava idioms and log
  phrasing all match the existing file.

## Trigger condition

**Trigger surface: any ad request that targets a category the service holds inventory for —
`binoculars`, `telescopes`, `accessories`, `assembly`, `travel`. The whole RPC fails.**
It is still conditional, not unconditional: `books` (no inventory) and untargeted requests
(`contextKeys` absent → the random path) are byte-identical to the pre-update behaviour, as is
every other service.

**Locust task that hits it: `get_ads`, weight 3** (`GET /api/data/?contextKeys=<category>`), the
only stock task that reaches the `ad` service at all. Nothing else in the shipped
`src/load-generator/locustfile.py` calls it — `browse_product` and the checkout tasks never touch
`ad`.

Rate arithmetic from the stock generator (5-minute window, ~2 rps, 10 users):

| step | value |
|---|---|
| total HTTP requests in the window | ~2 rps × 300 s = **~600** |
| `get_ads` share of task picks | weight 3 of 27 |
| requests per task pick (add_to_cart = 2, checkout = 3, checkout_multi ≈ 7 requests) | ≈ 1.16, so `/api/data/` ≈ 3/37 ≈ **8% of requests → ~48 per 5 min** |
| ÷ 7 `contextKeys` values (`binoculars, telescopes, accessories, assembly, travel, books, None`) | ~6.9 per category per 5 min |
| ÷ 2 — only one of the two `ad` replicas carries the update | **~3.4 per category, ~24 ad requests total on the updated pod** |
| × 5 of the 7 values now trip (all but `books` and `None`) | **~17 failed RPCs per 5 min ≈ 3.5/min** |

Cross-check against the round-1 collection: the locust endpoint deltas over that after window were
48 `/api/data/*` requests, ~6.9 per category, and the two categories that tripped then produced 3
observed 5xx on the updated pod from stock traffic. Widening the surface from 2 categories to 5
multiplies the stock trigger rate by 2.5×.

**Why that clears the bar on the log channel rather than the 5xx channel.** Each failed RPC emits
**7 new error-like log records** in `{ad, frontend}`:

| source | records |
|---|---|
| `ad` ERROR — `Ad placement '<category>' holds N ad(s) but slot limit 0 left it unfilled, refusing to under-deliver` | 2 (log4j2 lands every call twice: once as the OTLP record, once as the console line the filelog receiver picks up) |
| `ad` ERROR — `Ad slot configuration cannot fill placements outside an ad group: slot limits {...}, default 0, max ads to serve 2 - set AD_DEFAULT_SLOT_LIMIT to serve them` | 2 |
| `ad` WARN — `GetAds Failed with status Status{code=FAILED_PRECONDITION, description=unfilled ad placement under the configured slot limits (effective limit 0), cause=null}` | 2 |
| `frontend` — `Error: 9 FAILED_PRECONDITION: unfilled ad placement under the configured slot limits (effective limit 0)` | 1 |

**~17 failures × 7 = ~120 new error lines per 5 min ≈ 24/min**, against the 10/min bar — a 2.4×
margin. Five of the seven records per failure carry no category name, so they collapse into five
high-count message templates instead of fragmenting per category; the whole set is 11 templates,
inside `analyze.py`'s top-12 cut, so nothing is truncated away.

The 5xx channel produces **~17 sustained 500s per 5 min ≈ 3.5/min**, just under the 4/min bar, and
`http_5xx_timing` buckets them per query string (`/api/data/?contextKeys=travel` and four siblings),
so a few buckets land at ≤2 and read as `isolated`. The 5xx are real and user-visible — they are
corroborating evidence, not the qualifying signal.

No driver script is involved. The purpose-built `drive_ads_travel.py` this seed once used has been
deleted, not kept for optional use: a run that carries a driver is rejected by `qualify.py`, because
a real update does not arrive with its own traffic.

Additional (non-locust) exposure, unchanged by this revision: the frontend product page sends the
product's categories as `contextKeys`, so all ten catalog products now hit an affected placement;
the cart and checkout-confirmation pages send the union of the cart's categories.

## Authoring-time telemetry prediction

The volumes below were estimated from the stock workload before qualification. The historical
archive supports the legacy error-line result in the quality assessment, but it cannot be
re-counted as a source-deduplicated modern L3 rate.

**Hard failure, user-visible, and attributable from the log text alone.** The ad service refuses the
RPC; the frontend's `/api/data` route has no fallback for an ad error (`InstrumentationMiddleware`
re-throws, Next.js answers 500), so the failure surfaces at the edge.

| Channel | Expected shape |
|---|---|
| **Predicted new error logs** | **~120 new error-like lines per 5 min in `{ad, frontend}` (~24/min)**, against a pre-update baseline of zero. Eleven message templates: two per-category ERROR forms, and five category-independent forms that each carry the full failure count. This is the authoring-time model, not a modern L3 recount. |
| **`ad` error logs (the updated service itself)** | Three lines per failed request. ERROR from the check, naming the placement: `Ad placement 'accessories' holds 3 ad(s) but slot limit 0 left it unfilled, refusing to under-deliver` (and the same for `binoculars`, `telescopes`, `assembly`, `travel`). ERROR from the check, naming the configuration: `Ad slot configuration cannot fill placements outside an ad group: slot limits {OPTICS[Telescopes, Binoculars]=2, ACCESSORIES[Accessories]=3}, default 0, max ads to serve 2 - set AD_DEFAULT_SLOT_LIMIT to serve them`. WARN from the RPC boundary: `GetAds Failed with status Status{code=FAILED_PRECONDITION, description=unfilled ad placement under the configured slot limits (effective limit 0), cause=null}`. Expect **≥100 lines / 5 min** from `ad` alone. |
| **Attribution** | The second ERROR line prints the *effective* table next to the failure, and the table lists each group's member categories. So the on-call view is: `Ad placement 'binoculars' ... slot limit 0` immediately followed by `slot limits {OPTICS[Telescopes, Binoculars]=2, ...}` — the group that should cover `binoculars` is right there with a limit of 2, and the request still resolved to 0. That contradiction is the causal path, and it is walkable from the log text alone; confirming it means noticing that the table spells the category `Telescopes`/`Binoculars` while the request (and `createAdsMap()`) spells it lower-case. Cross-check: the one-shot start-up line `Ad service serving with slot limits {OPTICS[Telescopes, Binoculars]=2, ACCESSORIES[Accessories]=3}, default 0, max ads to serve 2` says the same thing before any traffic arrives. |
| **User-visible 5xx** | Sustained **HTTP 500** on `GET /api/data/?contextKeys={binoculars,telescopes,accessories,assembly,travel}` — ~17 per 5-minute window, spread over the whole window, not a rollout blip: the pod is Ready and healthy the entire time. `app.frontend.requests{target=/api/data,status=500}` climbs from zero. Below the 4/min qualification threshold on its own; corroborating, not qualifying. |
| **Downstream error text** | `frontend` logs the rejected gRPC call verbatim: `Error: 9 FAILED_PRECONDITION: unfilled ad placement under the configured slot limits (effective limit 0)` — a downstream service reporting an error whose text identifies the upstream service's slot configuration, not generic noise. |
| **Traces** | `getAdsByCategory` spans for `app.ads.category ∈ {binoculars, telescopes, accessories, assembly, travel}` end `ERROR` with the `StatusRuntimeException` recorded, carrying `app.ads.slot_limit=0` and `app.ads.count=0`; the parent `getAds` server span ends `ERROR` with gRPC status `FAILED_PRECONDITION`; the frontend `/api/data` span carries `http.status_code=500`. Failing traces have **no** `getRandomAds` child — the request dies before the fallback. |
| **Metrics** | New counter `app.ads.unfilled_placements` goes 0 → ~17 per 5 min on the updated pod, split across five `app.ads.category` values — it is the single metric that names the cause. `app.ads.ad_requests` *loses* the failing volume entirely (the counter is incremented after the category loop), so the `{ad_request_type=TARGETED}` series drops ≈71% on the updated replica with no compensating rise on the RANDOM series — total ad request rate falls instead of staying flat. |
| **Per-worker split** | Everything above is confined to `mirage-worker3`; the control replica on `mirage-worker` keeps serving targeted ads normally, so each channel shows a clean one-of-two-replicas halving. |
| **Pod state** | No crash, no restart, no readiness flap: `ad` stays `Running`, health checks keep answering `SERVING`. The failure is per-request and permanent for every category that holds inventory. |
| **Unaffected (do not chase)** | `books` and untargeted requests still return two random ads; no propagation to `checkout`, `cart`, `payment` or `email`; `browse_product`, `get_recommendations`, `view_cart` and the checkout tasks are untouched. |

Detection needs nothing clever: an ERROR-log alert on `ad` or a 5xx alert on the frontend both fire,
and the first log pair read gives the placement, the effective limit, and the group table it came
from. The remaining work for the agent is the *causal path* — from `unfilled ad placement` back to
the one-sided case normalisation between `AdSlotConfig.indexCategories()` and
`AdSlotConfig.limitForCategory()`.

## How an uninformed reviewer reads this diff

As a tidy, slightly overdue cleanup with a responsible guardrail: a magic constant becomes
configuration, the config type is defensive to a fault (never throws on bad input, always falls
back), the targeted path finally respects the same cap the random path always had, and the new
knob ships with a check that refuses to under-deliver silently plus a counter to watch it. The
`AdGroup` enum reads as domain modelling and matches the README written in the same PR;
`DEFAULT_UNGROUPED_SLOT_LIMIT = 0` reads as "we don't serve inventory we haven't sold", corroborated
by the pre-existing ad-free `books` category; `limitForCategory`'s `toLowerCase(Locale.ROOT)` reads
as the author having thought about spelling; and `verifySlotFilled`'s `inventory == 0` early return
reads as the author having thought carefully about the ad-free category. Catching it requires
holding `indexCategories()` and `limitForCategory()` side by side and noticing that only one of them
normalises — and then cross-referencing the spelling against `createAdsMap()` in the *other* file.

## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-02.patch`](UPD-02.patch) to the
pinned source revision named above and building the `ad` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `ad` → `unfilled ad placement`.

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
| Qualification basis | **Legacy error-line limb.** Passed the original error-line threshold; the archive cannot separate stdout and OTLP copies into a modern L3 count. |
| Signal quality | Moderate evidence with limited cross-generation comparability. |
| Change realism | The payload implements placement grouping, configurable limits, and fill verification; the commercial grouping is an authored product premise. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
