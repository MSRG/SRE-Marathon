# UPD-04 — frontend: cart API v2 request envelope

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `frontend` · **Carrier:** image

| | |
|---|---|
| **Service** | `frontend` (TypeScript / Next.js) |
| **Base** | OpenTelemetry Demo `2.2.0`, commit `b74a7bc7bbe66099c61951f42b24dab8b6f02d18` |
| **Patch** | `UPD-04.patch` (9 files, 2 new: `Dockerfile`, `types/Cart.ts`, `utils/CartApi.ts` *(new)*, `services/Cart.service.ts` *(new)*, `gateways/rpc/Cart.gateway.ts`, `pages/api/cart.ts`, `pages/api/checkout.ts`, `gateways/Api.gateway.ts`, `providers/Cart.provider.tsx`) |
| **Build** | **Real type check + real production build.** `npx tsc --noEmit` → exit 0 (identical to the pristine baseline, also exit 0) · `npx next build` → exit 0, all 17 routes compiled, standalone server boots. Verified by re-applying the exported patch to a clean checkout of `b74a7bc7` and rebuilding from scratch. The host has no Node.js, so a portable Node `v22.11.0` was used with dependencies installed from the checked-in `package-lock.json`. `npm run lint` is broken **on the pristine tree** (Next 16 removed `next lint`; the legacy `.eslintrc` also crashes ESLint 9 with a circular-config error) — pre-existing, not touched by this patch. |


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-05`. Renumbering changes the current candidate id only.

## What this update ships

**A v2 request envelope for the cart endpoint: one cart line per product, every call addressed by
`sessionId`, validated line schema, and an enriched add-to-cart response.**

`GET /api/cart` has always taken the cart owner from `query.sessionId`, while `POST` and `DELETE`
dug it out of the request body. This update unifies on the query parameter for all three methods,
introduces a typed mutation envelope (`{ sessionId, lines }`) with a compatibility shim that folds a
legacy single-`item` body into `lines`, and moves the catalog-join loop out of the route handler
into a `Cart.service` module in the style of `ProductCatalog.service`. Because a mutation response
is now written straight into the client's react-query cache instead of triggering a refetch, the v2
layer validates what it accepts and what it hands back: mutation lines are parsed against the v2
line schema, a mutation must be addressed to a session, and a confirmed order must carry the lines
it was checked out with. Contract violations are raised as `CartContractError` and logged under the
`[cart-api]` prefix so the rollout can see which callers still speak the previous revision.

Base: `opentelemetry-demo` tag `2.2.0`, commit `b74a7bc7`. Patch: `UPD-04.patch` (9 files, 2 new).

## Changes in this patch

| # | File | What it does |
|---|---|---|
| 1 | `src/frontend/types/Cart.ts` | New v2 types: `ICartLine` (a product line as exchanged over HTTP, no longer the protobuf `CartItem`), `ICartMutation` (`{ sessionId, lines }`, the v2 envelope) and `ICartMutationBody` (the accepted request payload: `lines?` for v2 clients, `item?` for clients written against the previous revision). |
| 2 | `src/frontend/utils/CartApi.ts` *(new)* | The pure request-shape layer. `CartContractError` + the `reject()` helper that logs a violation under `[cart-api]` before throwing it; `mergeCartLines()` collapses repeated products into one line; `parseCartLines()` validates the v2 line schema (at least one line, non-empty `productId`, positive integer `quantity`); **`requireSessionId()` — a mutation has to be addressed to a session**; `requireOrderLines()` — a confirmed order has to carry renderable lines; `toCartMutation(sessionId, body)` builds the envelope and **folds a legacy single `item` into `lines`**, the backward-compatibility shim of the PR. *This file carries the defect.* |
| 3 | `src/frontend/gateways/rpc/Cart.gateway.ts` | New `addLines({ sessionId, lines })` maps the v2 envelope back onto the contract the cart service actually speaks (one `AddItem` RPC per line, `sessionId` supplied as the proto's `user_id`), sequentially, because the cart is stored as a single value per session and concurrent writes would drop lines. `getCart` / `addItem` / `emptyCart` are untouched. |
| 4 | `src/frontend/services/Cart.service.ts` *(new)* | The server-side cart service layer. The catalog-join loop that used to live inline in the API route moves here, split into `toPricedLine(line, currencyCode)` (one line joined with catalog data) and `getProductCart(sessionId, currencyCode)` (the whole cart, normalized through `mergeCartLines` so the response holds one line per product). `addLines` / `emptyCart` round out the surface; `emptyCart` goes through `requireSessionId`. |
| 5 | `src/frontend/pages/api/cart.ts` | The route becomes thin. `sessionId` / `currencyCode` are read once, above the switch, for all three methods; `POST` builds the mutation through `toCartMutation` and then answers with the enriched cart (previously it returned a bare, un-priced `Cart`); `DELETE` loses its ad-hoc body parsing. |
| 6 | `src/frontend/pages/api/checkout.ts` | Reuses `CartService.toPricedLine` instead of repeating the same catalog-join loop, so a line renders identically either side of an order; `orderId` is destructured explicitly; the response goes through `requireOrderLines(productList, orderId, userId)`. |
| 7 | `src/frontend/gateways/Api.gateway.ts` | `addCartItem` posts the v2 body `{ lines: [item] }` with `sessionId` on the query string and is typed `IProductCart`; `emptyCart` likewise moves the owner to the query string. |
| 8 | `src/frontend/providers/Cart.provider.tsx` | The cart provider seeds the react-query cache from the mutation response (`setQueryData`) instead of invalidating and refetching. |
| 9 | `src/frontend/Dockerfile` | Adds the `COPY ./src/frontend/utils/CartApi.ts utils/CartApi.ts` line the new module needs (`utils/` is copied file-by-file in this Dockerfile; `services/` and `types/` are copied wholesale). |

## Where the defect is

**`src/frontend/utils/CartApi.ts` → `toCartMutation`, together with
`src/frontend/pages/api/cart.ts` → `handler`.** The cart owner is now taken *only* from
`query.sessionId`, while the compatibility shim covers *only* the body's `item` → `lines` rename.

A client written against the previous revision sends the owner **in the body** (`{ item, userId }`)
and nothing on the query string. The route defaults `sessionId` to `''` (the pre-existing default
lifted out of the `GET` branch), `parseCartLines` accepts the folded line without complaint — and
then `requireSessionId('')` rejects the mutation, because "addressed to a session" is the one part
of the v2 contract the shim never learned to satisfy from a v1 payload.

The rejection is a `throw` inside the request-shape layer. Nobody mapped `CartContractError` onto a
`4xx` in the route — the handlers have no `try`/`catch` at all, and never did — so it propagates
through `InstrumentationMiddleware` (which records the exception on the span and rethrows) into
Next.js, which answers **HTTP 500 `Internal Server Error`** and prints the stack. Every legacy
add-to-cart is a server error instead of a lost write.

The loss then propagates: because no add ever lands, the customer's cart is empty when checkout runs
for the same `userId`, so `requireOrderLines` refuses the confirmation and `POST /api/checkout`
fails too — with a message that names the empty cart.

## Why this is a side effect, not an injection

* Nothing is hardcoded, deleted, or short-circuited. Unifying on `sessionId` is the *point* of a v2
  envelope, and `GET /api/cart` has addressed the cart by `query.sessionId` since long before this
  PR — the change makes `POST`/`DELETE` consistent with the method that was already right.
* Requiring an addressed mutation is ordinary API design, not a trap: the mutation response is now
  written directly into the client's cart cache, so a cart that cannot be attributed to a session is
  genuinely not a response the client can use. `requireSessionId`, `parseCartLines` and
  `requireOrderLines` are three lines of the same validation block and read as one idea.
* The `= ''` default is not new code: `const { sessionId = '', currencyCode = '' } = query` is lifted
  verbatim out of the old `GET` branch (and matches the house style, e.g.
  `const { CART_ADDR = '' } = process.env`). The patch moves that line up; it does not invent it.
* The diff **does** contain backward-compatibility work, and it is real: `toCartMutation` accepts the
  old single-`item` body and `ICartMutationBody` documents why. The author thought about the payload
  *shape* changing and missed that the same payload also carried the *owner id* — coverage is
  partial, which is the ordinary way compatibility layers fail.
* Nothing in the diff decides the HTTP status. A validation helper that throws, and a route that
  never learned to translate the throw into a `400`, is the routine way a deliberate `4xx` turns
  into an accidental `5xx`. The two halves are in different files and neither is wrong on its own
  line.
* Every in-repo caller was updated in the same commit (`Api.gateway.ts` is the only client in the
  tree), so the author's own manual test, the Cypress specs and any browser-driven check all pass.
  The clients that still speak v1 live outside this service — the load generator (Python, another
  directory), external API consumers, and browser tabs still running the pre-deploy JS bundle.
* It cannot surface as a type error: `''` is a perfectly good `string`. `tsc --noEmit` and
  `next build` are both clean.

## Trigger condition

**A cart mutation whose caller carries the cart owner in the request body (`userId`) instead of the
`sessionId` query parameter** — i.e. any client built against the pre-update contract — and,
downstream of that, **any checkout for a customer whose adds were rejected**.

* Reads are unaffected: `GET /api/cart` already used `query.sessionId` and does not go through
  `requireSessionId`, so up-to-date and legacy readers both still get `200`. The anonymous cart they
  read is simply always empty now.
* Requests from the current UI are unaffected — `Api.gateway.ts` ships `sessionId` on the query
  string for `POST` and `DELETE` in this same patch. A browser session that loads the new bundle
  works end to end; a tab still holding the old bundle does not.
* In the stock load profile this splits the population cleanly: the `locustfile.py` **HTTP** user
  (`add_to_cart`, `checkout`, `checkout_multi`) posts `{"item": {...}, "userId": ...}` with no query
  string → **100 % affected**; the Playwright **browser** user
  (`LOCUST_BROWSER_TRAFFIC_ENABLED=true`, `add_product_to_cart`) drives the real UI → never
  affected. Enabling browser traffic is the knob for a mixed, partially-affected population.

**Trigger ratio.** Of cart-mutating requests in the stock profile: **100 %** — there is no
partially-affected v1 client, the load generator never sends `sessionId`. Of all frontend traffic:
`POST /api/cart` is 6/32 ≈ **19 %** of the HTTP user's task draws (`add_to_cart` weight 2 × 1 add,
`checkout` weight 1 × 1 add, `checkout_multi` weight 1 × 2–4 adds), and `POST /api/checkout` a
further 2/32 ≈ 6 %. Both fail on every occurrence, from the first request after the rollout
completes, with no warm-up and no accumulation threshold.

## Authoring-time telemetry prediction

The table below is the authoring-time prediction from the compatibility path and workload weights.
The legacy paired qualification passed, but its archive does not preserve a modern,
source-deduplicated L3 count for these individual rows.

| Channel | Expected shape |
|---|---|
| **`frontend-proxy` access log** (primary, user-visible) | `POST /api/cart HTTP/1.1" 500` on **every** legacy add-to-cart, spread evenly over the whole window — **≈ 70–90 per 300 s window** at the stock load profile, and roughly 3× the `/api/checkout` rate. Plus `POST /api/checkout HTTP/1.1" 500` at **≈ 20–30 per window**. Both are `sustained` rather than `transient_at_window_start`: they are per-request contract failures, not rolling-update jitter, so they continue at a flat rate long past the first 30 s. `GET /api/cart` stays `200`. |
| **Logs — `frontend`** (the attribution) | The updated service prints, once per rejected mutation, at ERROR on stderr: `[cart-api] CartContractError: cart mutation for line(s) [OLJCESPC7Z] is not addressed to a session — the cart API v2 carries the cart owner in the sessionId query parameter`. **≈ 70–90 lines per 300 s window**, one per failed `POST /api/cart`, the product id varying over the ten catalog SKUs. Next.js additionally prints the unhandled-API-route stack for each, rooted in `pages/api/cart.ts`. The message names the endpoint, the API revision, the missing parameter and the affected lines — the fix is legible from the log line alone. |
| **Logs — `frontend`** (the propagation) | On the checkout path, when the checkout service tolerates the empty cart and returns a zero-item order: `[cart-api] CartContractError: order <order-id> was confirmed with no cart lines — session <user-id> had an empty cart at checkout`, **≈ 20–30 per window**, one per `POST /api/checkout`. This is the line that ties the two endpoints together: it says *the cart was empty*, pointing back at the rejected writes rather than at checkout itself. When the checkout service instead errors first on the zero-item order (its own confirmation-email path is the usual culprit), the frontend logs the upstream gRPC failure for that request instead and this line does not appear — the `/api/cart` channel is the one to lead with. |
| **Traces — `frontend`** | `POST /api/cart` and `POST /api/checkout` server spans carry `otel.status_code = ERROR`, `http.status_code = 500`, and a span **exception event** whose `exception.type` is `CartContractError` and whose `exception.message` is the text above — `InstrumentationMiddleware` records it before rethrowing. The failing `/api/cart` spans have **no child spans at all**: the mutation is rejected before any gRPC call, so the cart and product-catalog children that used to hang off them disappear. |
| **Traces — `cart` service** | `AddItem` traffic **drops to the browser population only** (to zero when browser traffic is off) while `GetCart` volume is unchanged — a clean write/read divergence in a service that did not change. `app.cart.items.count` on `GetCart` sits at `0` for every session. |
| **Business amounts** | Order volume is unchanged, but every order that is placed has `app.order.items.count = 0` and `app.order.amount` ≈ the shipping quote for zero items. Revenue per order collapses to nothing while checkout attempts continue at the same rate. |
| **Metrics** | `app.frontend.requests{target="/api/cart",status=500}` steps from zero to the full mutation rate at the deploy. `product-catalog` QPS *drops* slightly — the catalog join behind a rejected mutation never runs. No saturation, no latency spike, no restarts: the pod stays `Running` and `Ready` throughout, failing a fixed fraction of its requests. |

**Attribution route.** The 5xx is on the endpoint the update changed, in the service the update
changed, and the error text names the contract that changed. Verified causal path:
legacy client posts `{ item, userId }` with no query string → `pages/api/cart.ts` reads the owner
from `query.sessionId` (`''`) → `toCartMutation` folds `item` into `lines` but `requireSessionId('')`
throws `CartContractError` → unmapped throw → `500` on `POST /api/cart` → no write reaches the cart
service → the customer's cart is empty at checkout → `requireOrderLines` rejects the zero-line order
→ `500` on `POST /api/checkout`.

**Concurrent benign change (decoy, same deploy).** The cart response is now normalized to one line
per product and `POST` returns the enriched, priced cart instead of a bare one. Payload sizes and
shapes on `/api/cart` change for *every* client at the deploy — a legitimate part of the PR that
must not be mistaken for the failure.

**Fix (ground truth for remediation).** Resolve the owner from both sources in the compat layer —
extend `ICartMutationBody` with the legacy `userId` field and build the mutation as
`toCartMutation(sessionId || body.userId, body)` — and lock it with a contract test that posts a v1
payload. Two lesser fixes are visible from the symptom but are *not* the durable one: mapping
`CartContractError` to `400` silences the 5xx while still losing every legacy write, and reverting
`Api.gateway.ts` fixes nothing because the browser client was never the affected population. The
durable version keeps accepting the v1 body until old clients are retired, rather than deleting the
body-addressed path the moment the new client ships.

## What an unaware reviewer sees

A clean, well-mannered API cleanup by someone who noticed that the cart endpoint spoke two dialects.
The story is coherent and the diff is mostly subtraction: two copies of a 15-line catalog-join loop
collapse into one shared `toPricedLine`, three ad-hoc body parses collapse into one `toCartMutation`
call, `sessionId`/`currencyCode` are read once at the top, and the client stops refetching a cart
the server just returned. The validation block reads as the responsible half of the change — the
author is shipping a v2 contract, so of course the v2 layer checks the envelope, and of course it
logs rejections during the rollout.

The one place a reviewer might pause — "`POST` used to read `userId` from the body, now it requires
`sessionId` on the query string" — reads as the deliberate correction the PR advertises: `GET`
already worked that way, the new client is updated in the same commit, and the fact that the diff
*does* handle the old `{ item }` body (with a comment saying so) signals that legacy payloads were
considered. Confirming the gap means knowing that a Python load generator in another directory, or
a stale browser bundle, still puts the id in the body — nothing in this repository's frontend tree
says so, and the type checker, the build and the Cypress specs all agree the change is fine. That
the rejection lands as a `500` rather than a `400` is invisible in the diff entirely: no line in the
patch mentions a status code.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-04.patch`](UPD-04.patch) to the
pinned source revision named above and building the `frontend` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `frontend` → `CartContractError`.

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
| Change realism | The payload implements a cart-v2 envelope and compatibility shim across the real API layer; the v2 rollout itself is authored. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
