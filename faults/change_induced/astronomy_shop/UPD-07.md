# UPD-07 — quote: rate-card driven shipping costs

> **SoCC'22 main type:** configuration · **subtype:** Configuration sync
> **Service:** `quote` (+ `frontend`) · **Carrier:** container environment (×2 images)
>
> **two images, one defect.** The defect is entirely in `quote`. In the proposed update, the
> `frontend` half adds the server-side cart estimate that exercises the same rate-card path; it is
> not a second defect carrier. Historical qualification covered the combined authored update, and
> causal attribution remains `quote`.


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-08`. Renumbering changes the current candidate id only.

## What this update ships

The per-item shipping cost stops being a literal in `calculateQuote()` and becomes a deployment
concern. The service now reads a *rate card* — a comma separated list of
`<minimum number of items>:<cost per item>` tiers — so that pricing can be changed without a
release, and so that bulk orders can eventually be quoted at a cheaper tier than single-item
orders. The variable holding it is named `QUOTE_RATE_CARD`; the name it shipped under before,
`QUOTE_COST_TABLE`, is deprecated but still read, so a deployment can be migrated after the image
rather than with it. The update also adds `GET /rates`, which reports the card the running process
resolved, and a `app.quote.cost.per_item` span attribute so the effective rate is visible per
request. Every default preserves the current flat `8.99`, so the release is intended to be
behaviour-neutral until a deployment supplies configured tiers.

Because the cost per item is now operator data rather than a literal in the source, the same
release adds a **price guard** around the amount the card produces. A card is a string someone can
edit — `1:0` instead of `1:8.99`, or a tier with its two columns the wrong way round — so before a
quote is handed out it is checked against the range the proposed update defines as billable: at least
`0.01`, and no more than `500.00` per item. A quote outside that range is refused with a `500` and
an error log naming the variable, rather than a shipment being given away or billed at a typo. The
guard is dead code on a correctly configured deployment: the flat `8.99` card lands in the middle
of the range at every order size.

A tiered card also changes the storefront payload. The proposed release moves the shipping estimate
server side: `GET /api/cart` and `POST /api/cart` both answer with a `shipping`
block — what the cart costs to ship as it stands, plus the per-item rate the order would reach at
the bulk tier — and the cart page renders its shipping line from the cart payload instead of making
a second round trip to `/api/shipping`. Both `/api/cart` handlers go through one service function,
so a cart read and a cart write can no longer disagree about what the page should show.

## Changes in this patch

| # | File | What it does |
|---|---|---|
| 1 | `src/quote/src/Application/Settings/EnvConfig.php` *(new)* | Environment reader that owns the rename table (`QUOTE_RATE_CARD` ← `QUOTE_COST_TABLE`): reads the current name, falls back to the previous one, and records a notice for each variable it had to fall back on. |
| 2 | `src/quote/src/Application/Pricing/RateCard.php` *(new)* | Parses a card string into ascending tiers; `costPerItem(int)` walks the tiers with an `8.99` default, `bulkCostPerItem()` returns the cheapest tier, `fromEnvironment()` builds the card the process was started with. **Carries the defect.** |
| 3 | `src/quote/src/Application/Pricing/PriceGuard.php` *(new)* | `assertBillable(costPerItem, numberOfItems, quote)` — bounds the amount a card produced: below `MINIMUM_BILLABLE_AMOUNT = 0.01` or above `MAXIMUM_COST_PER_ITEM = 500.0` throws, empty orders are exempt. **Turns the defect into a hard failure.** |
| 4 | `src/quote/src/Application/Pricing/PricingException.php` *(new)* | The refusal type. A `\RuntimeException` subclass so the guard's failure is distinguishable from a bad request. |
| 5 | `src/quote/app/settings.php` | Adds a `pricing.card` settings entry, resolved through `EnvConfig::get()` so the deprecated name keeps working. |
| 6 | `src/quote/app/dependencies.php` | Registers `RateCard` in the container from those settings, and logs one warning per deprecated variable the process fell back on. |
| 7 | `src/quote/app/routes.php` | `calculateQuote()` prices from the rate card instead of the `8.99` literal, taking the bulk tier for large orders; adds the `app.quote.cost.per_item` attribute; calls `PriceGuard::assertBillable()` before returning; marks the `calculate-quote` span `ERROR` and rethrows on refusal. `POST /getquote` catches `PricingException`, writes an `ERROR` log record, marks the server span, and answers **HTTP 500**. Adds the `GET /rates` route. **Reaches the defect.** |
| 8 | `src/quote/README.md` | Documents `QUOTE_RATE_CARD`, the deprecated `QUOTE_COST_TABLE`, `GET /rates`, and the billable range. |
| 9 | `src/frontend/services/Shipping.service.ts` *(new)* | Server-side pricing for the cart page: `getEstimate()` (skips the round trip for an empty cart), `getBulkRate()` — a quote for `bulkOrderItems`, divided by that same count — and `getCartShipping()`, which asks for both. **Reaches the defect from the cart page.** |
| 10 | `src/frontend/services/Cart.service.ts` *(new)* | `getCart(userId, currencyCode)` — the one place that builds the cart payload: resolve every line to a product, price the shipping block, return both. |
| 11 | `src/frontend/pages/api/cart.ts` | `GET` and `POST` both answer with `CartService.getCart(...)`, so the two verbs return the same shape. `DELETE` unchanged. |
| 12 | `src/frontend/types/Cart.ts` | Adds `ICartShipping` (`estimatedCost`, `bulkOrderItems`, `bulkCostPerItem`) and hangs it off `IProductCart` as an optional field. |
| 13 | `src/frontend/components/CartItems/CartItems.tsx` | Renders the shipping line from the cart payload and adds the bulk-tier row; the old `/api/shipping` query stays as the fallback for a payload that has no `shipping` block (`enabled: !shipping`). |
| 14 | `src/frontend/components/Cart/CartDetail.tsx`, `src/frontend/README.md` | Passes the block through from the cart provider; documents the new payload. |

No Dockerfile change is needed on either side: `COPY ./src/quote/src/ src/` is recursive, so the new
`Application/Pricing/` directory is picked up and PSR-4 already maps `App\` to `src/`; the frontend
Dockerfile copies `services/` wholesale, so `Shipping.service.ts` and `Cart.service.ts` land in the
build.

**Two images.** The storefront half carries no defect. Historical qualification placed that image
across the `frontend` deployment before the paired observation and changed only one `quote` pod for
the treatment, keeping causal attribution on the quote-side configuration path.

## Where the defect is

`src/quote/src/Application/Pricing/RateCard.php` — `RateCard::fromEnvironment()`:

```php
return self::fromString((string) getenv(self::RATE_CARD_VARIABLE));
```

This is the second read path for the same configuration value. The first one,
`app/settings.php` → `EnvConfig::get(RateCard::RATE_CARD_VARIABLE)`, goes through the config layer
that owns the rename table and therefore honours `QUOTE_COST_TABLE`. `fromEnvironment()` calls
`getenv()` directly and only ever sees the new name.

The empty card that results lands in the same file, `RateCard::bulkCostPerItem()`:

```php
$costs = array_values($this->tiers);

return (float) array_pop($costs);
```

`array_pop()` on an empty array returns `null` — silently, with no warning — and `(float) null` is
`0.0`. `app/routes.php::calculateQuote()` selects that method for orders at or above
`RateCard::BULK_ORDER_ITEMS`, so those orders price at `0.00`. Orders below the threshold go
through `costPerItem()`, which has an explicit `DEFAULT_COST_PER_ITEM = 8.99` and is therefore
unaffected.

Two callers ask for a bulk price. One is an order at or above `BULK_ORDER_ITEMS` (3) at checkout.
The other is every cart page: `ShippingService.getBulkRate()` quotes the same threshold so the cart
can show the rate the customer would reach, and that quote takes the same branch.

That `0.00` never leaves the process. `PriceGuard::assertBillable()`, added by the same PR one line
later, sees a total below the `0.01` minimum and throws, so the request ends as an HTTP 500 with

```
QUOTE_RATE_CARD priced 12 items at 0.00 per item: total 0.00 is below the 0.01 minimum billable amount
```

The guard is correct and the message is accurate — the card in force really did price the order at
nothing. What the message cannot say is *why* the card in force is empty when the deployment has a
card and `GET /rates` prints it.

## Why this is a side effect, not an injection

This is a compatibility layer that does not cover every call site — the most ordinary way a rename
goes wrong.

The shim is real, correct, and visible in the diff: `EnvConfig` holds the old→new mapping, warns
when it fires, and `settings.php` uses it. A reviewer checking "did they handle the rename?"
finds the handling and moves on. Nothing in `RateCard` mentions `QUOTE_COST_TABLE`, so there is no
place in the pricing code where the missing fallback is visible as an omission; the class simply
reads its own variable, which is what a self-contained class is supposed to do.

The direct `getenv()` is idiomatic *for this service*: `public/index.php` already reads
`QUOTE_PORT` and `IPV6_ENABLED` with bare `getenv()` calls while a Settings container exists a few
files away. And `calculateQuote()` is a free function with no container access, so a static factory
memoised with `static $rateCard; $rateCard ??= ...` — the exact idiom the same function already
uses for its metrics counter — is the natural thing to write there.

The second half is a defensive default that disagrees with its caller. `bulkCostPerItem()` reads
as "pop the cheapest tier off the card"; its behaviour on an empty card is never stated because the
card is assumed to be configured — the sibling method one screen up *does* have an explicit
default, which makes the class look like it defaults everywhere. Meanwhile the introspection
endpoint added by the same PR, `GET /rates`, is served from the container-built card and so reports
the correct tiers, actively confirming that the configuration "is fine".

The price guard is not part of the defect — it is the part of the PR that works. Externalising a
money value and bounding what the externalised value may produce is the same instinct, written in
the same change, and the bounds are symmetric (a floor *and* a ceiling) rather than shaped around
the failure. It is what makes the misconfiguration loud instead of expensive; it just cannot tell
the operator that the card it was handed is not the card the deployment published.

The storefront half is not part of the defect either. A rate the pricing service owns can only be
displayed by asking the pricing service for it: the frontend cannot read `QUOTE_RATE_CARD`, and
`GET /rates` is an ops endpoint on `quote` rather than something the shop is allowed to call, so
the cart page asks the shipping service what three items cost — the only pricing API it has. Every
line of that is reasonable; it just happens to be the call that keeps landing on the empty card.

Real-world class: **truth source duplicated, then only one copy migrated** — the config layer was
updated for the rename, a new consumer added in the same change was not.

## Trigger condition

Both must hold:

1. The pod's container env carries `QUOTE_COST_TABLE` (e.g. `1:8.99,10:8.49,25:7.99`) and **not**
   `QUOTE_RATE_CARD` — the state of a deployment that was not updated alongside the image. The card
   `calculateQuote()` resolves is then empty.
2. The request prices at the **bulk tier**: `numberOfItems >= 3` (`RateCard::BULK_ORDER_ITEMS`).
   Only that branch reads `bulkCostPerItem()`. Smaller orders keep the explicit `8.99` default and
   are priced exactly as they were in stock 2.2.0, so the pod stays correct for most of its traffic.

What changed with the storefront half is **which requests satisfy (2)**. While `checkout` was the
only caller of `quote`, the bulk tier was reached only by an order that happened to carry
`BULK_ORDER_ITEMS` or more items — and checkouts are among the rarest things the load generator
does. Now every cart page prices it as well: `shipping.bulkCostPerItem` in the `/api/cart` payload
is a quote at that same threshold, asked for on every cart read and every cart write.

The authored threshold is **3**. This record does not claim an external business basis for that
threshold.

### Trigger surface

| Path | Reaches `quote` with | Fires? |
|---|---|---|
| `GET /api/cart` → `CartService.getCart` → `ShippingService.getBulkRate` | `numberOfItems = BULK_ORDER_ITEMS` | **always** |
| `POST /api/cart` (same service function, after the item is added) | `numberOfItems = BULK_ORDER_ITEMS` | **always** |
| `POST /api/cart` / `GET /api/cart` for the cart's own items | the cart's item count (0 for a fresh session) | only if that cart already holds ≥ 3 items |
| `POST /api/checkout` → `checkout` → `shipping` | the order's item count | ≈ 40% of checkouts |
| everything else — product pages, ads, recommendations, reviews, index | never calls `quote` | no |

### Where that lands in the stock load generator

`src/load-generator/locustfile.py` runs 10 users at ~2 rps with task weights summing to 27. One
bulk quote is issued per `/api/cart` request, whatever the verb:

| Locust task | Weight | `/api/cart` requests it makes | Bulk quotes per 5 min |
|---|---|---|---|
| `view_cart` | 3 | 1 × `GET` | 3/27 × 2 rps × 300 s ≈ **67** |
| `add_to_cart` | 2 | 1 × `POST` | ≈ **44** |
| `checkout` | 1 | 1 × `POST` (its own inlined `add_to_cart`) | ≈ **22** |
| `checkout_multi` | 1 | 2–4 × `POST`, mean 3 | ≈ **67** |
| | | **total** | **≈ 200 per 5 min, cluster-wide** |

The updated pod is one of the two `quote` replicas behind the service, and `shipping` opens a fresh
connection per quote, so the split is close to even: **≈ 100 refusals per 5 minutes** on the updated
pod from the cart alone, plus ≈ 9 from the ≈ 40% of the 44 checkouts in the same window.

The pessimistic reading of the same number: in the round-2 window the edge proxy logged 117
`GET /api/cart` + 167 `POST /api/cart` + 55 `POST /api/checkout` in **ten** minutes, i.e. 142 cart
requests per 5 minutes rather than the 200 the weight table predicts, of which ≈ 64 land on the
updated pod. Either way the window clears both bars with room:

| Bar | Required per 5 min | Expected (measured-rate reading) |
|---|---|---|
| sustained user-visible 5xx | ≥ 20 | ≈ **69** (`/api/cart` ≈ 64 + `/api/checkout` ≈ 5) |
| new error lines on `quote` + downstream | ≥ 50 | ≈ **140** (≈ 2 lines per refusal) |

Round 2 measured 2.7 error lines/min from the checkout path alone; the cart path multiplies the
trigger surface by ~7 without touching the defect, the guard, or the item-count condition.

## Authoring-time telemetry prediction

This section combines code-path predictions with explicitly identified measurements above. Any
volume labelled as an estimate remains a prediction. The retained qualification basis is the
legacy sustained-5xx limb; its folded error-event rate was below 10/min.

The failure is a **hard, user-visible one**: the cart breaks. Every `/api/cart` request that is
priced by the mutated quote pod ends in a 500 — reads and writes alike — and so does ~40% of the
checkouts it serves. The refusal is logged by the updated service itself, in its own words, naming
its own configuration variable.

### The hard failures

| # | Where | Expected shape |
|---|---|---|
| 1 | **`quote` — the updated service, error logs** | One `ERROR` log record per refused request, body: `Pricing error, refusing to quote: QUOTE_RATE_CARD priced 3 items at 0.00 per item: total 0.00 is below the 0.01 minimum billable amount`. On the mutated pod only — **≈ 64–100 records per 5-minute window** (≈ 13–20/min against the ≥ 10/min bar), almost all of them the `3 items` variant from the cart's bulk-rate call. The item count varies for the checkout ones; everything else is byte-identical, so it normalises to a single high-count new log kind. It carries the string `refus` and so lands in the error-like bucket of `new_messages`. |
| 2 | **`quote` — HTTP status** | `POST /getquote` returns **500** on every bulk-tier request. Visible on stdout as `[…] "POST /getquote HTTP/1.1" 500 114` (the healthy replica keeps writing `200 5`), and in `http_server_request_duration_seconds_count{http_response_status_code="500"}` for `service_name="quote"`, which was flat zero before the update. Same-pod success and failure lines interleave for the whole window — this is not a rollout blip, and it does not decay. |
| 3 | **user-visible 5xx at `frontend-proxy` — the dominant channel** | `GET /api/cart` and `POST /api/cart` return **500** whenever the cart's bulk-rate quote lands on the mutated pod: ≈ 64 per 5 min, spread evenly over the window, both verbs. `POST /api/checkout` keeps its ≈ 5 per 5 min. `http_5xx_timing` should judge `/api/cart` **`sustained`**, not `transient_at_window_start`. |
| 4 | **`frontend` — the cart route's own error** | The cart handler throws whatever `ShippingGateway` throws, `InstrumentationMiddleware` marks the span and rethrows, and Next.js answers 500 and prints it: `Error: HTTP error: 500 Internal Server Error - Failed to get quote: status: 'Unknown error', self: "Failed to parse quote value as f64"`. One error-like line per failed cart request, same count as #3, and the text names *quote* — the frontend is not guessing at a downstream. |
| 5 | **direct downstream, `shipping`** | `POST /get-quote` returns 500 with body `Failed to get quote: status: 'Unknown error', self: "Failed to parse quote value as f64"`. `shipping` never checks quote's status code — it reads the body and parses it as an `f64`, so quote's JSON error object fails the parse. The text names *quote* twice and no other service. Its rate now tracks cart traffic, not checkout traffic. |
| 6 | **`checkout`** | On the checkout path only, `PlaceOrder` fails with gRPC `INTERNAL`, message `shipping quote failure: failed POST to email service: expected 200, got 500`, and `rpc_error_rate` for `checkout` rises. The failure is upstream of `chargeCard`, so no card is charged and the cart is not emptied on a failed checkout. |

**The write still lands.** `POST /api/cart` adds the item before the payload is priced, so a
customer who adds to cart gets a 500 from a request that succeeded: the item is in the cart, the
page says the shop is broken, and a retry adds it twice. The cart service is healthy throughout and
its own telemetry says so.

### Supporting channels

| Channel | Expected shape |
|---|---|
| Traces | The `calculate-quote` span carries `StatusCode::ERROR` with the refusal as its description and an exception event (`App\Application\Pricing\PricingException`); the `POST /getquote` server span is `ERROR` with the same description and a `Quote refused, no price returned` event. Error spans propagate up the chain `quote → shipping → frontend` for the cart and `quote → shipping → checkout → frontend` for the order, so the causal path is walkable from the failing user request straight to the pod that refused. |
| Metrics | Not silent any more. `quotes` (the manual counter) now increments only on *successful* quotes, so on the mutated pod it collapses while its `/getquote` request rate rises — a counter/traffic divergence localised to one pod. `app.frontend.requests{target="/api/cart",status=500}` is the same signal from the other end. `app_payment_transactions_total` and `app_confirmation_counter_total` still fall ≈20% cluster-wide, because the checkout failures land before payment. `app.shipping.items_count` counts every attempt, so it *rises* — shipping is being asked for more quotes than ever while fewer of them are answered. |
| Span attributes | `app.quote.cost.per_item = 0` and `app.quote.cost.total = 0` whenever `app.quote.items.count >= 3`, on the mutated pod only, and now they sit on `ERROR` spans. Healthy replicas emit neither attribute at all — `app.quote.cost.per_item` is new in this release. |
| Logs (unchanged from before) | `Calculated quote` with a correct `total` still appears for every request below the bulk threshold — including the estimate for a non-empty cart, which is priced from the same card in the same process. Once per process, at first request, a `WARNING`: `QUOTE_COST_TABLE is deprecated and will be removed, set QUOTE_RATE_CARD instead` — the one line that connects the refusal to the rename. |
| Resources / liveness | Unchanged. No crash, no restart, no OOM, no latency shift, no CPU or memory change. The pod stays `Running` and `Ready` throughout; it is refusing work, not failing to run. |

### Attribution and the decoy

The chain that attributes correctly is #1 → #2 → #5 → #4: `quote` logs the refusal, names
`QUOTE_RATE_CARD` and the exact amounts, returns the 500 itself, `shipping` reports its failure as
"Failed to get quote … parse quote value", and the frontend's cart route repeats that text
verbatim. Nothing about that points anywhere but `quote`. The cart path is the shorter of the two
chains — three hops from the user-visible 500 to the pod that refused, with no `checkout` in it.

The chain that attributes **wrongly** is #6. `checkout`'s error string for a non-200 from *shipping*
is hard-coded as `failed POST to email service` — a copy-paste bug in the upstream demo at
`src/checkout/main.go`, present in stock 2.2.0 and untouched by this patch. An operator (or a
scoring pass) that reads only checkout's message will be pointed at `email`, which is healthy and
uninvolved. This is a genuine consequence of the fault, not background noise, but the service it
names is wrong; credit for identifying the source must come from the `quote`/`shipping` evidence,
not from that string.

### Counter-evidence trap

`GET /rates` on the mutated pod returns the correct card
(`{"variable":"QUOTE_RATE_CARD","tiers":{"1":8.99},"bulkOrderItems":3}`), because the
introspection path is the one the shim covers. So the operator has a service that is loudly
refusing to quote *because its rate card is empty*, an env var that plainly contains a card, a
deprecation warning saying the shim handled it, and an ops endpoint added by this very release that
confirms the card resolved. Everything says the configuration is fine except the pricing path
itself, which reads the variable a second time without the shim.

## What an unaware reviewer sees

A tidy configuration-externalisation PR: a rename with a deprecation shim that warns, an ops
endpoint to verify the resolved value, a new cost-per-item span attribute, defaults chosen so that
the flat `8.99` is preserved everywhere — and a price guard that refuses to bill an amount an
operator-editable card should never have produced, which is exactly the review comment such a PR
would otherwise attract.

On the storefront side, an equally ordinary change: the cart page stops making a second round trip
for its shipping line, both `/api/cart` verbs answer through one service function so they cannot
disagree, and the cart can display the configured tier. The whole
thing succeeds on a deployment whose configuration is in sync; the exact amount follows the card
that deployment supplies.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-07.patch`](UPD-07.patch) to the
pinned source revision named above and building the `quote`, `frontend` images. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `quote` → `refusing to quote`, `frontend` → `Ships at this rate per item on orders of`.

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
| Qualification basis | **Legacy sustained-5xx limb.** Passed the original sustained 5xx threshold; the folded error-event limb was below 10/min. |
| Signal quality | Moderate evidence with a legacy-only basis; do not compare its folded error rate with modern L3 passes. |
| Change realism | The payload implements rate-card configuration and a cart shipping estimate; it does not claim this feature is on the upstream roadmap. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
