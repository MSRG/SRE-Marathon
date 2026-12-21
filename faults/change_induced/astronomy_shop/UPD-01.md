# UPD-01 — money: settle and display amounts in the currency's minor unit

> **SoCC'22 main type:** code · **subtype:** Code change or buggy features  
> **Service:** `frontend` + `checkout` · **Carrier:** image (×2)
>
> **two images.** The same minor-unit conversion approach is implemented in TypeScript and Go.
> The `frontend` copy is the primary carrier; `checkout` carries the related reconciliation path.
> The observed defect is the conversion and truncation behaviour described below, not an omitted
> table entry.

> **Historical carrier rationale.** The rate bar is unreachable on the
> checkout path: the stock generator places **7.75 orders/min** in total (measured, see *Trigger
> condition*), so the updated replica sees ~3.9 — even a 100 %-failing checkout tops out at ~19
> sustained 5xx per 5 min, under the 20 bar, and there is nothing to tune. The same minor-unit
> quantizer that this PR adds to checkout is also added to the storefront, where it sits on
> `GET /api/products/{id}` — **7.4× the traffic of checkout** and `browse_product`'s only endpoint.
> The authoring qualification therefore used **`frontend`** as the primary carrier. `checkout`
> remains the second implementation of the same change and supplies the related reconciliation
> path, but it was not needed to clear the historical rate bar.

| | |
|---|---|
| **Service** | `frontend` (Next.js / TypeScript) — **primary carrier**; `checkout` (Go) — same PR, second copy of the defect |
| **Base** | OpenTelemetry Demo `2.2.0`, commit `b74a7bc7bbe66099c61951f42b24dab8b6f02d18` |
| **SoCC'22 subclass** | Code change or buggy features |
| **Patch** | `UPD-01.patch` (10 files: `src/frontend/utils/Money.ts` *(new)*, `src/frontend/services/ProductCatalog.service.ts`, `src/frontend/components/ProductPrice/ProductPrice.tsx`, `src/frontend/components/CartItems/CartItems.tsx`, `src/frontend/pages/cart/checkout/[orderId]/index.tsx`, `src/frontend/Dockerfile`, `src/checkout/main.go`, `src/checkout/main_test.go` *(new)*, `src/checkout/money/currency.go` *(new)*, `src/checkout/money/currency_test.go` *(new)*) |
| **Build** | Both images built from the pinned tree with this patch applied. The frontend build type-checked the new module and touched callers before compiling all routes; the checkout half passed formatting, vet, and unit checks. Image inspection found `PriceIntegrityError` and `[product-api]` in the frontend output and `order total audit failed` in the checkout binary, all absent from baseline. |
| **Historical carrier** | container image; the measured qualification used one `frontend` replica as the primary carrier |


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-01`. Renumbering changes the current candidate id only.

## What this update ships

**PR title — money: settle and display amounts in the currency's minor unit.**

One PR, one idea, two services. Amounts in this system are `google.type.Money` (`units` +
`nanos`), and every place that had to turn one into a figure a customer sees — or add two of them
up — had rolled its own arithmetic: a `strconv.ParseFloat(fmt.Sprintf("%d.%02d", …))` hack in
checkout (three copies), `units + nanos / 1000000000` in the storefront's price component, and two
hand-rolled nanos-overflow loops in the cart and order-summary pages. This PR gives each service
one money module built around the **minor unit** — cents for USD, whole units for a zero-decimal
currency such as JPY — and makes both of them check, before an amount is shown or charged, that
the amount really is expressible in the currency it is denominated in.

**Storefront half (`src/frontend`, the primary carrier).** A new `utils/Money.ts` owns
`toAmount` / `toMinorUnits` / `fromMinorUnits` / `sumAmounts` / `formatAmount`, plus
`settleAmount`, which restates a price in the minor unit of its own currency and **refuses it if
that changes the amount**. `ProductCatalogService` now runs every price it serves through
`settleAmount` at the single point where prices are already resolved (`getProductPrice`), so the
figure the storefront shows is by construction the figure checkout will settle. The three
hand-rolled money arithmetic sites are replaced by the module.

**Checkout half (`src/checkout`, unchanged from the previous revision).** The same idea on the
order: one resolved settlement currency per order, a named total summary, and an audit of the
grand total against the order's own line totals plus shipping **counted in that currency's minor
unit**, run before the card is charged.

The original description of the checkout half follows.

**Original PR description — checkout: settle orders in one currency, audit the total, and report a
currency-aware breakdown.**

Checkout used to pass the raw `PlaceOrderRequest.UserCurrency` string straight into three separate
conversions (each item price, the shipping quote) and then sum the results, trusting that everything
came back denominated the same way. If it did not, `money.Sum` returned `ErrMismatchingCurrency` and
`money.Must` panicked the gRPC handler. This update makes the order's currency an explicit, resolved
property: a settlement-currency registry in the `money` package, one resolution point per order, a
named total summary in place of the inline loop, an **audit of the finished total against the
itemized order the customer agreed to — run before the card is charged** — and a proper
currency-aware breakdown (line totals / subtotal / shipping / total) on the checkout span and the
order log record. Three copies of a `strconv.ParseFloat(fmt.Sprintf("%d.%02d", …))` formatting hack
are replaced by `money.ToFloat`, and `strconv` leaves the import block.

The audit is the new capability that changes behaviour at run time. It asks two things of every
order before the card is charged: that the settlement currency is the currency the customer was
quoted in, and that the amount about to be charged **equals the order's own line totals plus
shipping, counted in the minor unit of that currency** — cents for USD, whole units for a
zero-decimal currency. An order that does not reconcile is **rejected** (gRPC `INTERNAL`, ERROR log
record) instead of being charged, confirmed, shipped and written to the `orders` topic at an amount
its own receipt does not add up to.

## Changes in this patch

| # | File | What it does |
|---|---|---|
| 1 | `src/checkout/money/currency.go` *(new)* | Settlement-currency registry for the `money` package: `DefaultCurrencyCode`, the `settlementCurrencies` table (currency code → fraction digits) mirroring the currency service's conversion table, and the helpers `SettlementCurrency(code)`, `MinorUnits(code)`, `minorScale(code)`, **`MinorAmount(*pb.Money)`**, `ToFloat(*pb.Money)`, `NormalizeCode(code)`. **This file carries the defect** — in `MinorAmount` (see below). |
| 2 | `src/checkout/money/currency_test.go` *(new)* | Table tests in the style of `money_test.go`: case/whitespace normalization, the fallback for an unknown code (`XBT`), minor-unit conversion (2 digits vs. `JPY` 0 digits, negatives, surplus precision), currency-aware rounding in `ToFloat`. |
| 3 | `src/checkout/main.go` — `orderLine` / `orderTotals` / `summarizeOrderTotals` | The inline total loop in `PlaceOrder` is lifted into a named summary that keeps the **per-line total** (unit cost × ordered quantity — the number that appears on a receipt line) alongside the item subtotal, the shipping cost and the grand total, all in the order's settlement currency. `PlaceOrder` charges `totals.grandTotal`. The subtotal is folded from the first line rather than from a zero `Money`, because the demo's `money.Sum` mis-normalizes `0 + (sub-unit amount)` into `units=1, nanos<0`, which `IsValid` then rejects and `money.Must` panics on — reachable in stock traffic whenever the `0.99` book is the first line of a cart, and a crash is not the failure mode this problem is designed around. |
| 4 | `src/checkout/main.go` — **`auditOrderTotals` + its call site** *(new behaviour)* | Before `chargeCard`, the summarized order is reconciled against the itemization the customer agreed to: the settlement currency must equal the quoted code, every line total and the shipping cost must be denominated in it, and **the grand total must equal the sum of the line totals plus shipping when both sides are expressed in the currency's minor unit**. On failure `PlaceOrder` writes an **ERROR** log record (`order total audit failed: …`) and returns `codes.Internal` — no charge, no shipment, no confirmation, no Kafka record. |
| 5 | `src/checkout/main.go` — `prepareOrderItemsAndShippingQuoteFromCart` | Resolves the settlement currency once (`out.currencyCode = money.SettlementCurrency(userCurrency)`, stored on the new `orderPrep.currencyCode` field) and uses that one code for both `prepOrderItems` and the shipping `convertCurrency` call, so item prices, shipping and the total provably share a currency. |
| 6 | `src/checkout/main.go` — telemetry | `money.ToFloat` replaces the three `ParseFloat` hacks; the checkout span and the `order placed` record gain `app.order.currency.code` and `app.order.items.amount` next to the existing `app.order.amount` / `app.shipping.amount`. Drive-by lint fix: `status.Errorf(codes.Internal, err.Error())` → `status.Error(...)`. |
| 7 | `src/checkout/main_test.go` *(new)* | Table tests for `auditOrderTotals`: an order that reconciles, a quoted code needing normalization, no currency quoted, a zero-decimal settlement currency, settled in another currency, a line priced in another currency, shipping priced in another currency. |
| 8 | `src/frontend/utils/Money.ts` *(new)* | The storefront's money module: `NANOS_PER_UNIT`, the `MINOR_UNIT_DIGITS` table (currency code → fraction digits, mirroring the currency service's table, same list as the Go side), `normalizeCurrencyCode`, `minorUnitDigits`, `toAmount`, **`toMinorUnits`**, **`fromMinorUnits`**, `sumAmounts`, `formatAmount`, `isSameAmount`, `PriceIntegrityError` and **`settleAmount`**. **This file carries the storefront copy of the defect** — in the `toMinorUnits`/`fromMinorUnits` pair (see below). |
| 9 | `src/frontend/services/ProductCatalog.service.ts` — `getProductPrice` + new `priceProduct` *(new behaviour)* | `getProductPrice` already was the one place where a product's price is resolved (converted if a currency was asked for, passed through otherwise); it now ends with `settleAmount(quoted)`. The duplicated "spread the product, replace `priceUsd`" block in `listProducts` and `getProduct` is lifted into `priceProduct`, which logs the product id alongside a `PriceIntegrityError` and rethrows. A price that cannot be settled therefore fails the request instead of being displayed. |
| 10 | `src/frontend/components/ProductPrice/ProductPrice.tsx` | `units + nanos / 1000000000` → `toAmount(price)`, and `toFixed(2)` → `toFixed(minorUnitDigits(currencyCode))`, so a zero-decimal currency stops being rendered with two fake decimal places. |
| 11 | `src/frontend/components/CartItems/CartItems.tsx` · `src/frontend/pages/cart/checkout/[orderId]/index.tsx` | The two hand-rolled nanos-overflow loops (`nanoSum % 1000000000`, `Math.floor(nanoSum / 1000000000)`, the mutate-in-place `itemTotal`) are replaced by `toMinorUnits` / `fromMinorUnits` / `sumAmounts`. Pure consolidation — these are client components and they do not audit. |
| 12 | `src/frontend/Dockerfile` | One line: `COPY ./src/frontend/utils/Money.ts utils/Money.ts`, next to the existing `utils/Request.ts` line. The Dockerfile copies `utils/` selectively, so a new util has to be listed. |

The checkout `Dockerfile` needs no change: it already does `COPY ./src/checkout/money/ money/`, so
the new `money` file ships; `main_test.go` is a test file and is not part of the built binary. The
frontend `Dockerfile` needs the one `COPY` line above — verified by building the image and finding
`PriceIntegrityError` in the exported filesystem.

## Where the defect is

One defect, written twice — once per language, because the same helper was needed on both sides of
the PR. **The storefront copy is the one that carries the rate**; the checkout copy is the original
and is described after it.

### Storefront copy (primary): `src/frontend/utils/Money.ts` → `toMinorUnits` / `fromMinorUnits`, read by `settleAmount`

```ts
export function toAmount({ units, nanos }: Money): number {
  return units + nanos / NANOS_PER_UNIT;
}

export function toMinorUnits(amount: Money): number {
  return Math.trunc(toAmount(amount) * minorUnitScale(amount.currencyCode));
}

export function fromMinorUnits(minorUnits: number, currencyCode: string): Money {
  const amount = minorUnits / minorUnitScale(currencyCode);
  const units = Math.trunc(amount);

  return { currencyCode, units, nanos: Math.trunc((amount - units) * NANOS_PER_UNIT) };
}
```

Both `Math.trunc`s are the module's stated, documented policy: *quantizing an amount drops
precision, it never invents it, so an amount is never restated above the one the customer was
quoted.* Each function is correct read on its own, and the pair is exact for every amount a
`double` can hold exactly.

The consequence chain, on `OLJCESPC7Z` (catalogue price `units = 101, nanos = 960000000`):

1. The price leaves the catalogue as exact integers. Nothing lossy has happened yet.
2. `toAmount` puts it into a JavaScript `number` — there is no other numeric type in the language.
   `101.96` is not a binary fraction, so the nearest `double` is
   `101.9599999999999937472…`, a hair **below** the price.
3. `toMinorUnits` multiplies by 100. Here the rounding of the multiply happens to land back on
   `10196`, so the cent survives: this step looks correct, and on a spot check it *is*.
4. `fromMinorUnits` divides back — `10196 / 100` returns the same `101.9599999999999937472…` —
   takes `units = 101`, and truncates the fractional part `0.9599999999999937472…` × 10⁹ to
   **`959999999`** nanos.
5. `settleAmount` compares the round trip with its input, finds `101 units + 959999999 nanos`
   where it put in `101 units + 960000000 nanos`, and **refuses the price**.

Either truncation is enough on its own, and which one bites depends on the price. Over the ten
catalogue prices:

| Price | `toMinorUnits` | reads back as | outcome |
|---|---|---|---|
| `OLJCESPC7Z` 101.96 | 10196 | 101 units + **959999999** nanos | refused (lost in `fromMinorUnits`) |
| `66VCHSJNUP` 349.95 | 34995 | 349 units + **949999999** nanos | refused (lost in `fromMinorUnits`) |
| `1YMWWN1N4O` 129.95 | **12994** | 129 units + **939999999** nanos | refused (a whole cent lost in `toMinorUnits`) |
| `L9ECAV7KIM` 21.95 | 2195 | 21 units + **949999999** nanos | refused (lost in `fromMinorUnits`) |
| `2ZYFJ3GM2N` 209.95 | 20995 | 209 units + **949999999** nanos | refused (lost in `fromMinorUnits`) |
| `LS4PSXUNUM` 57.08 | 5708 | 57 units + **79999999** nanos | refused (lost in `fromMinorUnits`) |
| `0PUK6V6EV0` 175.00 | 17500 | 175 units + 0 nanos | served |
| `9SIQT8TOJO` 3599.00 | 359900 | 3599 units + 0 nanos | served |
| `6E92ZMYYFZ` 69.95 | 6995 | 69 units + 950000000 nanos | served |
| `HQTGWGPNH4` 0.99 | 99 | 0 units + 990000000 nanos | served |

**6 of the 10 catalogue prices are refused.** Note that `69.95` survives and `209.95` does not, and
that `129.95` fails one step earlier than the rest: there is no rule of thumb separating the two
columns, because the dividing line is the binary expansion of the price, not anything a reader can
see in the decimal one.

### Checkout copy (original): `src/checkout/money/currency.go` → `MinorAmount`, read by `auditOrderTotals`

```go
func MinorAmount(m *pb.Money) int64 {
	scale := minorScale(m.GetCurrencyCode())
	return m.GetUnits()*scale + int64(m.GetNanos())*scale/nanosMod
}
```

The helper is documented as dropping, never carrying, the precision a currency cannot express, so
that an amount is never restated above what the customer was quoted. It is exact integer arithmetic
— no float anywhere — and on its own it is correct.

The consequence chain:

1. Every amount in an order arrives from `Currency/Convert`, whose response is built by
   `getUnitsAndNanos` in `src/currency/src/server.cpp` — `long nano = rem * pow(10,9)`, a
   truncation of a `double`. A converted price therefore lands one nano *below* the round figure:
   the catalogue's `101.96` comes back as `101.959999999`, `21.95` as `21.949999999`, and so on.
   This is the currency service's own arithmetic and predates this update.
2. `MinorAmount` cuts that residue off: `101.959999999 → 10195` cents, not `10196`. Each such line
   loses very slightly less than one whole cent.
3. Change 4 sums the *cut* line totals and compares them with the *cut* grand total. The grand total
   is summed first in full nanos and cut once, so the residues that were thrown away per line are
   still inside it. As soon as the discarded residues add up to one whole minor unit — two
   residue-carrying parts are enough — the two sides differ by a cent or more.
4. The audit reads that as an order whose receipt does not add up, and **rejects it**.

So the bad value does not stop where it is produced: rounding the parts and rounding the whole are
done at different points in the same request, and the new audit — added in the same PR, for an
unrelated and entirely reasonable reason — is what turns the gap between them into a hard,
attributable failure.

## Why this is a side effect, not an injection

* **The storefront half is the most ordinary money code in the repository.** `units + nanos / 1e9`
  is the exact expression the old `ProductPrice` component already used, on the line this PR
  deletes; the PR's contribution is to move it into a module and give it a name. There is no other
  numeric type in JavaScript to move it to.
* **Both truncations follow one written policy** — *drop precision, never invent it, so an amount is
  never restated above what the customer was quoted* — stated in the doc comments and applied
  consistently in both directions and in both languages. Rounding half-up would be just as
  defensible and just as wrong; the defect is not the direction, it is that the amount is
  quantized twice, through a float, and then compared with itself.
* **`settleAmount` is correct and necessary.** Showing a price the storefront cannot settle at is
  exactly the failure the check exists to prevent, and refusing to quote is the responsible branch
  — the same branch the checkout half takes for the same reason. Both halves are individually
  right; the defect lives only in the seam.
* **The audit is what makes it visible, and it is the newest thing in the PR** — which is why the
  causal path terminates at a check written in the same commit, not at a piece of ancient code.
* Nothing is hardcoded, deleted or short-circuited. Every line is a normal thing to write: a
  currency registry, an integer minor-unit conversion, one resolution point instead of passing a raw
  string down three call sites, and a pre-charge reconciliation of the amount.
* The truncation itself is a **deliberate, defensible policy**, stated in the doc comment and
  covered by a test: money is never rounded up onto a customer. Rounding half-up instead would be
  just as defensible and just as wrong here; the defect is not the direction, it is that the same
  order is quantized at two different granularities in the same request.
* The audit itself is **correct and necessary**, and it is written against a different risk: the
  amount that reaches the card drifting away from the itemization the customer accepted. Charging a
  total that the order's own lines do not add up to is a chargeback-grade error, so refusing to
  settle is the responsible branch. Both halves are individually right; the defect lives only in the
  seam — the quantizer assumes it is the last step before display, and the audit assumes quantizing
  the parts and quantizing the whole commute.
* The bug is **rounding residue**, the single most common way money code breaks in production, and
  it is invisible in exact decimal arithmetic: `Σ trunc(xᵢ) = trunc(Σ xᵢ)` holds for every amount a
  currency can actually express, and fails only for the sub-cent dust the currency service emits.
* The old code had no notion of "minor unit" at all — it summed nanos and formatted with
  `fmt.Sprintf("%d.%02d", …)` — so there is no previous behaviour to diff against. There is no
  previous quantizer.
* The tests pass and even exercise the truncation directly (`1.999999999 USD → 199`), which makes it
  look deliberate and reviewed. No test builds an order out of amounts that carry residue, so the
  seam is invisible to CI.
* Not greppable: the defect is the semantics of one integer division in a five-line helper. No
  string, no constant and no flag marks it, and no line of the diff is wrong when read on its own.

## Trigger condition

**Trigger surface.** Any storefront response that carries a product price. Prices are resolved in
exactly one place — `ProductCatalogService.getProductPrice` — and that place now ends with
`settleAmount`, so the trigger sits on **the price itself**: a catalogue price whose decimal value
is not exactly representable as an IEEE-754 `double` does not survive the round trip through its
currency's minor unit and is refused with an HTTP 500. No user attribute, no currency, no persona,
no session, no timing is involved.

**Which prices.** Running the shipped `toMinorUnits` / `fromMinorUnits` over the ten catalogue
prices in `src/postgresql/init.sql` — the exact ten product ids the stock generator draws from:

| Refused (6/10) | Served (4/10) |
|---|---|
| `OLJCESPC7Z` 101.96 → reads back 101.959999999 | `0PUK6V6EV0` 175.00 |
| `66VCHSJNUP` 349.95 → 349.949999999 | `9SIQT8TOJO` 3599.00 |
| `1YMWWN1N4O` 129.95 → 129.939999999 | `6E92ZMYYFZ` 69.95 |
| `L9ECAV7KIM` 21.95 → 21.949999999 | `HQTGWGPNH4` 0.99 |
| `2ZYFJ3GM2N` 209.95 → 209.949999999 | |
| `LS4PSXUNUM` 57.08 → 57.079999999 | |

So **60 % of single-product fetches** are refused — `69.95` survives while `209.95` does not, which
is the point: the condition is the binary expansion of the price, not a property anyone can read
off the catalogue.

This table is not hand-derived. It was produced by evaluating the shipped `toMinorUnits` and
`fromMinorUnits` functions in the built image's V8 runtime over the ten catalogue prices, so the
arithmetic is the payload's rather than a reimplementation of it.

**Which locust tasks it lands on.** Everything below is derived from `src/load-generator/locustfile.py`
and `src/postgresql/init.sql` — no driver script, no new API surface, no change to the generator.

Task weights sum to 32 (`flood_home`'s weight 5 is a no-op while `loadGeneratorFloodHomepage` is 0).
Counting the requests each task issues, per 32 units of task weight:

| Endpoint | Issued by (task, weight) | Requests per 32 weight units |
|---|---|---|
| `GET /api/products/{id}` | **`browse_product` (10)** · `add_to_cart` (2) · `checkout` (1, via its inner `add_to_cart`) · `checkout_multi` (1, 2–4 items) | **16** |
| `GET /api/recommendations` | `get_recommendations` (3) — the response prices up to 4 products | 3 |
| `POST /api/checkout` | `checkout` (1) · `checkout_multi` (1) — the response prices every ordered item | 2 |

`GET /api/products/{id}` is therefore **8× the volume of `POST /api/checkout`**, which the measured
counters confirm (7.4×). Measured stock-load rates, from the locust endpoint counters of the
`final/UPD-01` 20-minute window:

| Endpoint | reqs / 20 min | reqs / min |
|---|---|---|
| `GET /api/products/{id}` (all 10 ids) | 1152 | **57.6** |
| `GET /api/cart` + `POST /api/cart` | 433 | 21.7 |
| `GET /api/recommendations` | 210 | 10.5 |
| `POST /api/checkout` | 155 | 7.75 |

**Estimated rate, per 5-minute collection window, on the updated replica** (the deployment is
pinned to one healthy replica plus one fault pod, so the fault pod serves ~½ of the traffic — the
measured split for the previous revision was 49 %):

| Endpoint | Task (weight) | reqs / 5 min | on updated replica | hit rate | refusals / 5 min |
|---|---|---|---|---|---|
| `GET /api/products/{id}` | **`browse_product` (10)**, `add_to_cart` (2), `checkout` (1), `checkout_multi` (1) | 288 | 144 | 60 % (6 of 10 prices) | **86** |
| `GET /api/recommendations` | `get_recommendations` (3) | 53 | 26 | ≥99 % (4 priced products per response) | **26** |
| `POST /api/checkout` | `checkout` (1), `checkout_multi` (1) | 39 | 19 | 60 % (1 item) / 84–97 % (2–4 items), 76 % blended | **14** |
| **total** | | | | | **≈126** |

The authoring-time rate model predicts **≈126 user-visible 500s and ≥126 new ERROR log lines per
5-minute window** — **6.3×** the sustained-5xx bar (20) and **2.5×** the new-error-line bar (50), without any
driver traffic. `browse_product` on its own contributes 86 and clears both bars unaided.

The previous revision put the whole trigger on `POST /api/checkout` — weight 1 + 1, the two lowest
in the file. At the measured 7.75 orders/min the updated replica sees ~3.9/min, so even a
100 %-failing checkout yields ~19 sustained 5xx per 5 min: **below the bar with the trigger rate
already maxed out.** That path is kept (it is where the causal story starts) but it is no longer
what carries the rate; its own contribution is ~6 refusals per 5-minute window.

**Still conditional, not universal.**

* **Deterministic and price-bound.** Same product, same outcome, every time. No timing, no
  concurrency, no retry recovers it and no retry avoids it.
* **4 of the 10 products are served normally**, so 40 % of product views on the updated replica
  return 200 with a correct price. An agent that samples one product can easily see nothing wrong.
* **`view_cart` (weight 3) is untouched** — the stock task sends no `sessionId`, so the cart it
  reads is empty and there are no prices to settle. This is a good discriminator: the route is
  wired to the same code, the amount is what decides.
* **`index` (1), `get_ads` (3), `get_product_reviews` (2), `ask_product_ai_assistant` (1) and
  `POST /api/cart` never touch a price and never fail.**
* Nothing about any request is malformed. The customer browses catalogue products at catalogue
  prices.

### The checkout half of the trigger (unchanged, kept for the causal path)

An order in which **the sub-cent residues of its own parts add up to at least one whole minor unit**
— that is, an order with at least two residue-carrying parts among its line totals and its shipping
cost. The trigger sits on the amounts themselves, on the path every single checkout walks; no user
attribute, no currency, no rare persona is involved.

* **Deterministic.** Given the same cart, the outcome is fixed: no timing, no concurrency, no retry
  recovers it, and no retry avoids it.
* **State-dependent, not universal.** An order whose parts are all exact — or which has only one
  residue-carrying part — reconciles and settles exactly as before. All non-checkout traffic is
  untouched.
* Nothing about the request is malformed. The customer buys catalogue products at catalogue prices.

**Estimated rate under the stock load generator.** Everything below is derived from
`src/load-generator/locustfile.py`, `src/postgresql/init.sql` (catalogue prices) and the currency
service's own conversion arithmetic — no driver script, no new API surface.

| Input from the generator | Value |
|---|---|
| `checkout` (weight 1) | one `add_to_cart`, so exactly **1 line**, quantity `random.choice([1,2,3,4,5,10])` |
| `checkout_multi` (weight 1) | 2–4 `add_to_cart` calls, so **2–4 lines** (fewer when the same product is drawn twice — the cart merges quantities), total quantity 2–40 |
| products drawn from | the generator's 10 product IDs, uniformly |
| shipping quote | `8.99 × total cart quantity` (quote service), converted like every other amount |

Measured against the pinned catalogue, **6 of the 10 products the generator picks from** come back
from `Currency/Convert` carrying residue (`101.959999999`, `349.949999999`, `129.949999999`,
`21.949999999`, `209.949999999`, `57.799999999`); the other 4 (`175.00`, `3599.00`, `69.95`,
`0.99`) come back exact. Of the 40 reachable item counts, **18 produce a residue-carrying shipping
quote** (counts 3, 6, 7, 9, 12, 14, 15, 18, 21, 24, 25, 27, 28, 29, 30, 31, 35, 36).

| Checkout path | Share | Rate | Why |
|---|---|---|---|
| `checkout` (1 line) | 50 % | **10.13 %** | needs the one product to carry residue (6/10) **and** the shipping quote for that quantity to carry residue (only `quantity = 3` of the six draws) |
| `checkout_multi` (2–4 lines) | 50 % | **72.84 %** | 3–5 parts, ≥2 of them carrying residue is the common case |
| **blended** | 100 % | **41.56 %** | |

The three rates are not hand-derived: they were measured by driving `summarizeOrderTotals` /
`auditOrderTotals` — the shipped functions — over 200 000 carts generated exactly as the stock
locustfile generates them, with the currency service's `getDouble`/`getUnitsAndNanos`, the quote
service's `round(8.99 × n, 2)` and the shipping service's `create_quote_from_float` reproduced from
their sources. The harness is a scratch test and is not part of the patch.

So roughly **42 % of all checkouts are rejected** — but the *measured* run put that at 37 % of the
orders the updated replica served (26 rejections out of 70), and that is the whole problem with
this half: the rate is fine, the path is starving. `POST /api/checkout` runs at **7.75 req/min**,
so the updated replica sees ~3.9/min and 37 % of it is **1.3 rejections/min**. Even at a 100 %
trigger rate the ceiling is ~3.9/min → ~19 sustained 5xx per 5-minute window, under the bar of 20,
with nothing left to tune. This is why the trigger was moved onto the price path rather than
sharpened further.

Two secondary properties worth recording for oracle design: the failure rate is strongly
**multi-item-skewed** (72.8 % vs. 10.1 %), and the discrepancy is small and bounded — 1 minor unit
on most rejected orders, 2–4 on the largest carts.

## Authoring-time telemetry prediction

The shapes and volumes in this section were predictions used to assess the candidate before the
historical run. They are not a substitute for the legacy paired qualification recorded in the
quality assessment.

The fault is **not** gray. Every refused price produces a user-visible 500, an ERROR log record in
the service that was updated, and an error span — and the error text names the quantization, the
currency, the product and both sides of the mismatch.

| Channel | Expected shape |
|---|---|
| **User-visible 5xx** (criterion 1) | `GET /api/products/{id}` returns **HTTP 500** for 6 of the 10 ids the generator draws; `GET /api/recommendations` for ≈ every request; `POST /api/checkout` for ~76 %. Spread evenly across the whole window — a price-dependent refusal, not rolling-update jitter. In `frontend-proxy` access logs: `"GET /api/products/OLJCESPC7Z HTTP/1.1" 500`. Estimate **≈126 sustained 500s per 5-minute window** on the updated replica, against a bar of 20. `http_5xx_timing` verdict expected: `sustained`, on several endpoints at once (`/api/products/OLJCESPC7Z`, `/api/products/66VCHSJNUP`, … one per refused id, plus `/api/recommendations` and `/api/checkout`) — the *set* of failing endpoints is itself the signature. |
| **Updated service's own error logs** (criterion 2) | `frontend` emits one ERROR record per refusal: `[product-api] PriceIntegrityError: product OLJCESPC7Z: 101.96 USD does not survive its own minor unit: 10196 minor units read back as 101 units + 959999999 nanos, not 101 units + 960000000 nanos`, followed by the Next.js unhandled-API-route error record for the same request. Estimate **≥126 records / 5 min** against the 50-per-window bar; the product id and the two numbers vary, the shape does not. Before the deploy the frontend emits no `PriceIntegrityError` at all — a new message *kind*, not a volume shift. |
| **Attribution text** (criterion 3) | The message names the concept the PR introduced (**minor unit**), the currency, the product id, and both sides of the round trip — enough to walk straight to `utils/Money.ts` in the service that was updated. No unrelated-noise route (a cold-start `UNAVAILABLE`, an email-service blip, a flagd reconnect) produces this string. |
| **Traces** | `GET /api/products/[productId]/index` server spans go to status **ERROR** with `http.status_code = 500` — but their child `grpc.oteldemo.ProductCatalogService/GetProduct` span is **OK**, every time. A healthy child under a failing parent is the discriminating trace observation: the price was fetched successfully and then refused inside the frontend. Error spans and OK spans interleave continuously throughout the window, sliced by `product.id`. |
| **Downstream is healthy — and that is the point** | `product-catalog`, `currency`, `cart`, `recommendation` and `ad` show unchanged volume and zero errors. Nothing downstream of the frontend is degraded; an agent that follows the service graph outward from the 500s finds nothing and has to look *inside* the changed service. |
| **`/api/checkout` is a trap** | The order is placed, charged, shipped, confirmed and published to Kafka **before** the response is priced, so a 500 on `/api/checkout` does *not* mean the order failed. `checkout`, `payment`, `email`, `accounting` and `fraud-detection` all show normal order volume while the customer sees an error and never learns the order id. Remediation scoring should treat "no orders are being lost" as a false comfort here. |
| **Metrics** | `app.frontend.requests{target=/api/products/…,status=500}` becomes non-zero and stays there, on six distinct `target` values; `{target=/api/recommendations,status=500}` likewise. `/api/cart` and `/api/data` stay at `status=200`. Request *rate* into the frontend is unchanged — only the status mix moves. |
| **What does *not* move** | No restarts, no `CrashLoopBackOff`, no CPU/memory shift, no latency change on surviving requests. `view_cart`, `get_ads`, `get_product_reviews`, `ask_product_ai_assistant`, `index` and `POST /api/cart` are all clean. The currency mix is irrelevant. Four of the ten products are served correctly for the whole window. |

**If the `checkout` image is swapped too** (optional second half of the same PR): `checkout` adds
its own ERROR records — `order total audit failed: order settles at 61763 USD minor units but its 2
line totals plus shipping add up to 61761` — at ~6 per 5-minute window, with the rejected orders
never reaching `chargeCard` / `shipOrder` / `sendOrderConfirmation` / the Kafka producer. Small in
volume, valuable for diagnosis: it shows the *same* quantize-the-parts-then-quantize-the-whole
mistake in a second language, which is what makes the root cause the module and not a typo.

**Predicted signature for `verify_signals.py`** (the previous one no longer fires, since the
carrier moved):

```python
V2_SIGNATURES["UPD-01"] = [("frontend", "PriceIntegrityError"),
                           ("checkout", "order total audit failed")]
```

`qualify.py`'s `EXPECTS["UPD-01"]` already contains `frontend`, so no change is needed there.

**Concurrent benign change (decoy, part of the same deploy).** Two real improvements ship in the
same PR and must not be confused with the refusals: `money.ToFloat` fixes checkout's old
`fmt.Sprintf("%d.%02d", …)` formatting, which always truncated span/log amounts to `.00`; and
`ProductPrice` now formats with `minorUnitDigits(currencyCode)`, so a zero-decimal currency stops
being rendered with two fake decimal places. Both shift amount series by <1 % across **all**
traffic, including the traffic that succeeds.

**Detection route (for oracle design).** Cheapest: grep `PriceIntegrityError` in `frontend` logs,
or `GET /api/products/` 500s in `frontend-proxy`. The verified causal path is: catalogue price as
exact integers (`units=101, nanos=960000000`) → `toAmount` puts it in an IEEE-754 `double`
(`101.9599999999999937…`) → `toMinorUnits` quantizes it (`10196`) → `fromMinorUnits`'s `Math.trunc`
drops the hair on the way back (`959999999` nanos; on `129.95` it is `toMinorUnits` that loses a
whole cent instead) → `settleAmount` finds the round trip changed the amount → `PriceIntegrityError` →
`InstrumentationMiddleware` records the exception → HTTP 500. The discriminating observations are
that the failure correlates with **which product**, i.e. with the price, and not with currency,
user, session or time; that it is unchanged by retries; and that the downstream span for the same
request is healthy.

**Fix (ground truth for remediation).** Quantize with integers, never through a float. In the
storefront, `toMinorUnits` should read the fields directly
(`units * scale + Math.trunc(nanos / (NANOS_PER_UNIT / scale))`) and `fromMinorUnits` should invert
that exactly (`units = Math.trunc(minorUnits / scale)`, `nanos = (minorUnits % scale) * (NANOS_PER_UNIT / scale)`);
`toAmount` then survives as a display-only helper. In checkout, quantize once: reconcile in the
minor unit only after the whole order has been summed in full precision, or equivalently quantize
each converted amount as it enters the order, so lines, subtotal and total are all built from
already-quantized values. The durable fix is the integer one on both sides — it removes the dust
from the amount itself, so no later consumer can re-derive a different figure. Two tempting wrong
fixes the durability oracle should mark: **deleting `settleAmount` / `auditOrderTotals`** (restores
the 200s while shipping a displayed price that differs from the charged one), and **switching the
truncations to `Math.round`** (silences these ten prices, keeps the float, and leaves the same
class of failure waiting for the first price whose expansion rounds the other way).

## How an uninformed reviewer reads this diff

As a tidy, slightly overdue piece of housekeeping — on both sides. The storefront half deletes two
hand-rolled nanos-overflow loops and an inline `units + nanos / 1000000000`, and replaces them with
one module that has a currency table, a documented quantization policy and an invariant check. The
one question that would expose it — *"is `toMinorUnits(m)` computed from the fields, or from a
`double`?"* — requires noticing that `toAmount` exists at all in the path, and then knowing that
`101.96` is not a binary fraction. The local reasoning that a reviewer actually applies —
"`fromMinorUnits` is the inverse of `toMinorUnits`, so the round trip is a no-op" — is exactly the
reasoning that fails. The tell that is *not* there: no test builds a `Money` out of a catalogue
price and round-trips it.

The checkout half reads as follows. The story is coherent: *"we were passing a raw
customer currency string into three separate conversions and then summing the results; let's resolve
the settlement currency once, sum through one helper, check the number before we charge it, and
report the breakdown properly."* The diff deletes more concepts than it adds — a hand-rolled total
loop and three copies of a `ParseFloat` formatting hack disappear; `strconv` leaves the import
block.

The pieces a reviewer would actually stop on all read as *defensive*: `MinorAmount` is exact integer
arithmetic in a file where the alternative would have been a float, its truncation is documented as
a deliberate never-round-up-onto-the-customer policy and has a test, and the audit prevents a real
customer-facing error (charging a total the receipt does not add up to). Reconciling an invoice
against its own line items reads as a conventional defensive check.

The one question that would expose it — *"is the grand total quantized before or after the lines
are?"* — requires noticing that `summarizeOrderTotals` sums in full nanos while `auditOrderTotals`
quantizes each part first, and then knowing that the amounts coming back from the currency service
carry sub-cent dust at all. That last fact lives in a `double`-to-`nanos` truncation in a C++ file
in another service. Nothing in this PR points at it, and the local reasoning — "both sides use the
same helper, so they must agree" — is exactly the reasoning that fails.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-01.patch`](UPD-01.patch) to the
pinned source revision named above and building the `frontend`, `checkout` images. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `frontend` → `PriceIntegrityError`, `checkout` → `order total audit failed`.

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
| Change realism | The payload consolidates money handling across frontend and checkout and adds real settlement checks; it does not claim an upstream roadmap item. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
