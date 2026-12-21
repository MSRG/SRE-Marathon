# UPD-03 — payment: idempotent charges, reward accrual, and structured charge errors

> **SoCC'22 main type:** code · **subtype:** Datatype, validation, exception handling
> **Service:** `payment` · **Carrier:** image

| | |
|---|---|
| **Service** | `payment` (Node.js, `src/payment`) |
| **Base** | OpenTelemetry Demo `2.2.0`, commit `b74a7bc7bbe66099c61951f42b24dab8b6f02d18` |
| **Patch** | `UPD-03.patch` (`sha256:a38cac456f608897e5afca3f2980f354bfc0fbf482a53ea097cda28835c01238`) |
| **SoCC'22 subclass** | Datatype, validation, exception handling |
| **Shape** | 7 files, +288 / −33, one coherent feature PR |
| **Build** | passed syntax checks for all six JavaScript modules; the full payment image built and all new modules resolved in its distroless runtime |


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-04`. Renumbering changes the current candidate id only.

## PR title (what the update claims to do)

**payment: collapse duplicate charges onto one transaction, accrue loyalty reward points on the
settlement receipt, and report failures with a structured error reason**

## What this update ships

Three capabilities, one PR:

1. **Idempotent charges.** A process-local charge cache keyed on an `idempotency-key` metadata
   header (falling back to a content hash of card + amount + currency) so a client retry returns
   the original transaction instead of taking the money twice.
2. **Reward accrual on the settlement receipt.** A charge now produces a *receipt* — the record
   that goes into the cache, into the transaction log and into the replay answer. Alongside the
   settled amount in minor units, the receipt carries the reward points the charge earned at the
   customer's loyalty standing, and a guard refuses to settle a receipt whose figures do not add
   up to numbers.
3. **Structured charge errors.** A `ChargeError` type with a `reason` and the matching gRPC status,
   so `PaymentService/Charge` stops answering every failure with a bare `UNKNOWN`, and the handler
   logs client rejections at `warn` and its own failures at `error`.

## Changes in this patch

### 1. `src/payment/idempotency.js` — new file

A process-local `ChargeCache` (a `Map` with a 5-minute retention window, `get` / `set` / `prune`),
plus `deriveIdempotencyKey(request, suppliedKey)` and the `IDEMPOTENCY_KEY_HEADER` constant
(`idempotency-key`). A caller that supplies the metadata key gets exact idempotency; a caller that
does not still gets best-effort duplicate suppression, because the fallback key is
`sha256(cardNumber | units.nanos | currencyCode)`.

### 2. `src/payment/chargeError.js` — new file

A `ChargeError extends Error` carrying a `reason` string and the matching gRPC `code`
(`INVALID_CREDIT_CARD` / `UNSUPPORTED_CARD_TYPE` / `EXPIRED_CREDIT_CARD` → `INVALID_ARGUMENT`,
`PAYMENT_DECLINED` → `FAILED_PRECONDITION`, `RECEIPT_NOT_SETTLED` → `INTERNAL`, anything unmapped
→ `INTERNAL`), plus `toServiceError(err)` which wraps whatever else escapes the charge pipeline so
the handler always answers with a well-formed service error instead of a bare `Error`.

### 3. `src/payment/loyalty.js` — new file

The loyalty module: `REWARD_PROGRAM` (accrual terms every standing inherits — unit, rounding,
expiry), `REWARD_TIERS` (the accrual rate per standing that earns points), and `standingFor(level)`,
which returns `{ level, rewards }` with `rewards` merged from the programme terms and the
standing's own entry.

### 4. `src/payment/chargeReceipt.js` — new file

`toMinorUnits(amount)` (a proto `Money` as a whole number of minor units, tolerant of `units`
arriving as a number, a string or a Long from proto-loader), `accruedPoints(minorUnits, rewards)`
(points at the standing's rate per 100 minor units), `buildReceipt({...})` (the settled record:
transaction id, card facts, amount, standing, and a `settlement` block holding
`amountMinorUnits` + `rewardPoints`), and `assertSettles(receipt)`, which refuses to settle a
receipt whose `settlement` figures are not finite numbers.

### 5. `src/payment/charge.js` — refactor + the new feature

* the four inline validations become two helpers, `inspectCreditCard(creditCard)` (card facts:
  type, validity, expiry, last four) and `assertChargeable(card)` (throws `ChargeError`); the
  transaction id is now minted *after* validation rather than before it;
* loyalty handling moves out to `loyalty.js`; the sampled level goes through `standingFor()`;
* the settle path now builds a receipt (`buildReceipt`), asserts it settles (`assertSettles`),
  caches the receipt, and reports `receipt.settlement.rewardPoints` on the counter, the span and
  the `Transaction complete.` log line;
* the idempotent-replay branch: derive the key, look it up, and on a hit re-emit the original
  receipt's attributes via `replayedAttributes(receipt)` and return the original `transactionId`
  without settling again;
* new instrumentation: `app.payment.idempotent_replays` counter, `app.payment.reward_points`
  counter, `app.payment.idempotent_replay` and `app.loyalty.reward_points` span attributes.

### 6. `src/payment/index.js` — wiring

Reads `idempotency-key` off `call.metadata` and passes it through as
`charge.charge(call.request, { idempotencyKey })`; the catch block runs everything through
`toServiceError`, stamps `app.payment.error_reason` on the server span, and splits the severity —
`logger.warn(..., "Charge rejected.")` for a card we turned away, `logger.error(..., "Charge
failed.")` for anything that came back `INTERNAL`.

### 7. `src/payment/Dockerfile` — packaging

Four `COPY` lines for the four new modules. This repo's Dockerfile copies source file by file, so
a new module that is not listed here simply is not in the image.

## Where the defect is

Three hops across three files.

**Hop 1 — `src/payment/loyalty.js`.** The reward table covers the standings that accrue:

```js
const REWARD_TIERS = {
  platinum: { multiplier: 3 },
  gold: { multiplier: 2 }
};

function standingFor(level) {
  return {
    level,
    rewards: { ...REWARD_PROGRAM, ...REWARD_TIERS[level] }
  };
}
```

`LOYALTY_LEVEL` in `charge.js` still has **four** members. For `silver` and `bronze`,
`REWARD_TIERS[level]` is `undefined` — and spreading `undefined` is legal and silent, so
`standingFor` returns a perfectly well-formed `rewards` object that simply has **no `multiplier`
key**. Nothing throws, nothing is `undefined` at the top level, and the object prints fine in a
log.

**Hop 2 — `src/payment/chargeReceipt.js`.** The bad value travels one function further:

```js
function accruedPoints(minorUnits, rewards) {
  return Math.round((minorUnits * rewards.multiplier) / 100);
}
```

`minorUnits * undefined` is `NaN`; `Math.round(NaN)` is `NaN`. The receipt is built with
`settlement.rewardPoints = NaN` and still looks structurally complete.

**Hop 3 — `src/payment/chargeReceipt.js`, the new guard.** The receipt is what gets cached, logged
and replayed, so the update refuses to settle one whose figures are not numbers:

```js
function assertSettles(receipt) {
  for (const [figure, value] of Object.entries(receipt.settlement)) {
    if (!Number.isFinite(value)) {
      throw new ChargeError(
        'RECEIPT_NOT_SETTLED',
        `Charge ${receipt.transactionId} was not settled: receipt figure "${figure}" is not a number.`
      );
    }
  }
}
```

The guard is the only thing in the chain that is loud. It fires on every silver and bronze charge,
and the charge fails.

### Why this is a side effect of the update, not an injection

Nothing here is written to fail. Each piece is individually correct and individually justified:

* `REWARD_TIERS` lists only the standings that earn points **because the entry standings earn
  nothing** — that is the intended business rule, stated by the comment above the table, and the
  table is complete with respect to its own purpose;
* the object spread `{ ...REWARD_PROGRAM, ...REWARD_TIERS[level] }` is the ordinary way to merge
  programme-wide terms with a tier's own settings, and it never throws — which is precisely why
  the missing key survives the constructor and travels;
* `accruedPoints(minorUnits, rewards)` takes a parameter *named* `rewards`; a reader assumes the
  caller has handed it a rewards object, and it has — the object just does not carry a rate. The
  fact that a standing can lack one is two files away;
* `assertSettles()` is defensive programming on a record that is about to be cached and logged —
  the kind of check a reviewer asks for, not one they question.

The failure is the product of a table that is complete for its own purpose meeting a consumer that
inherited an assumption nobody wrote down, which is the ordinary way a new module inherits an old
one. There is no literal constant substituted, no deleted check, no dead branch, and no marker
token (`hardcode` / `fault` / `inject` / `TODO` / `FIXME` / `XXX` do not appear anywhere in the
diff).

## Trigger condition

**Any charge whose sampled loyalty standing is `silver` or `bronze`.**

`random(LOYALTY_LEVEL)` samples uniformly from four standings on every charge that reaches the
settle path, so **50 % of settled charges fail**, independently, with no warm-up and no cache
dependency. There is no second condition.

Consequences that matter for the benchmark:

* every `platinum` / `gold` charge succeeds and accrues points normally — the feature demonstrably
  works, which is what makes the failure look like something other than "the new feature is
  broken";
* the discriminating attribute is on the failing span itself: `app.loyalty.level` is stamped
  *before* the receipt is built, so slicing `PaymentService/Charge` error rate by
  `app.loyalty.level` splits cleanly at 100 % / 0 %;
* a retry re-samples the standing, so retries succeed about half the time — the failure looks
  flaky per-order but is a hard 50 % in aggregate;
* it is **not** pod-local and **not** cache-dependent: restarting a replica does not quiet it, and
  it is present from the first request after rollout. A remediation policy that reaches for a
  restart gets nothing.

Measured on a stubbed driver (real `charge.js` / `chargeReceipt.js` / `loyalty.js` /
`chargeError.js` / `idempotency.js`, dependencies stubbed, amounts drawn from the demo product
catalog + the `8.99`/item shipping quote, natural random standing):

```
charges: 6000  ok: 3909  failed: 2091  (34.8 % overall)
reasons: { RECEIPT_NOT_SETTLED: 2091 }
```

The overall figure is depressed only because the stub's tiny key space made ~30 % of the calls
idempotent replays (which bypass the settle path); of the charges that actually reached settlement,
**2091 / 4197 = 49.8 %** failed. Under real workload traffic — distinct carts, multiple replicas —
the replay share was expected to be near zero, so the authoring model put the failure share at
**~45–50 % of charges that reached this path**.
Forced per standing: platinum and gold settle (`rewardPoints` 2848 / 1899 on a $949.45 order),
silver and bronze throw `RECEIPT_NOT_SETTLED`.

## Re-measured on the fork substrate

> ✅ **Reproduces, and above its recorded value.** Measured twice, and the pair is the point.
>
> | | recorded | with the order path broken | with it repaired |
> |---|---:|---:|---:|
> | `not settled` (payment) | 40 | **0** | **50** |
> | `Charge failed` (payment) | 40 | **0** | **50** |
> | `/api/checkout` 5xx per minute | — | no endpoint moved | **0 → 3.19** |
>
> The first run measured nothing at all, and the patch was not why. `payment` is reached only by a
> completed checkout, and the router was balancing every *request* rather than every session, so a
> cart and the checkout that followed landed on different sites: 89% of checkouts failed with
> nothing injected, and roughly two orders reached `payment` per five-minute window. With session
> affinity in place — checkout now succeeds at 8.00/min against 0.00/min failing — the same image
> clears its recorded count without a line of the patch changing.

## Authoring-time telemetry prediction

This section records the prediction made from the code path and stub exercise. The historical
qualification was narrower: the sustained-5xx limb passed at exactly 4.0/min, while the folded
error-event limb remained below 10/min.

This update fails **hard and visibly**. It is not a silent-degradation card.

| Channel | Expected hard failure |
|---|---|
| **`frontend` `POST /api/checkout`** | The code path predicts sustained HTTP 500s on the affected checkout share. The historical run measured a sustained 5xx rate of **4.0/min**; the earlier “tens per minute” estimate was not observed. |
| **`payment` own error logs** | `logger.error` lines carry `reason: "RECEIPT_NOT_SETTLED"` and identify the non-finite receipt figure. Their predicted volume is not a modern L3 measurement. |
| **`payment` gRPC server span** | `oteldemo.PaymentService/Charge` spans with `StatusCode=ERROR`, `app.payment.error_reason = "RECEIPT_NOT_SETTLED"`, `rpc.grpc.status_code = 13 (INTERNAL)`, and a recorded exception whose message names the receipt figure. Error ratio a flat ~50 % band. |
| **`checkout` error logs + span** | `PlaceOrder` fails at `chargeCard`: `failed to charge card: rpc error: code = Internal desc = Charge <transaction-id> was not settled: receipt figure "rewardPoints" is not a number.` — **the downstream error text quotes payment's own message verbatim**, so the attribution chain frontend → checkout → payment is readable off a single log line. `PlaceOrder` returns `codes.Internal` at the same ~50 % rate. |
| **`app.loyalty.level` span attribute** | The discriminating cut, and it is on the *failing* span. `silver` + `bronze` → 100 % error; `platinum` + `gold` → 0 % error. This is the intended diagnosis path: slice payment's error rate by `app.loyalty.level`, land on the two standings, read `REWARD_TIERS`. |
| **`app.payment.transactions` counter** | Rate roughly **halves** against the checkout attempt rate — the counter is only reached after `assertSettles`. |
| **`app.payment.reward_points` counter** | Only ever incremented by platinum/gold accruals; the series exists but accounts for ~half the charges it should. |
| **order pipeline** | ~50 % fewer orders on the Kafka `orders` topic, so `accounting` and `fraud-detection` throughput drops in step. No *errors* there — they simply see half the volume. This is corroborating evidence, not the signal. |
| trace shape | On failing charges the manual `charge` child span is **absent** (started, never ended on the throw path — same as the pre-existing validation throws), so failing traces are structurally thinner than healthy ones. |
| latency | Unaffected. This is an error-rate fault, not a saturation fault. |

**Attribution clue in one line:** `receipt figure "rewardPoints" is not a number` — it names
payment's own new concept (the settlement receipt), names the exact figure, and appears in
payment's ERROR logs, in the payment span's recorded exception, and again inside checkout's
`failed to charge card:` line.

## How an uninformed reviewer reads this diff

As a tidy, slightly over-eager platform PR. The story is coherent end to end: someone was asked to
stop double-charging on client retries, added a small in-process cache with a retention window and
an `idempotency-key` header, pulled the loyalty programme into its own module now that it actually
accrues something, gave the settled charge a real receipt record, and while in the file cleaned up
the charge flow — pulled the card checks into `inspectCreditCard` / `assertChargeable`, stopped
minting a transaction id for cards that get rejected, introduced a real error type so the gRPC
status is no longer always `UNKNOWN`, and split log severity between client rejections and internal
failures. Each is a plausible defensive change within the authored update.

The specific things a reviewer is likely to comment on are all the *wrong* things: that the cache
is process-local and therefore not real idempotency across replicas (the author would answer
"best-effort, documented"), that `prune()` is O(n) on every `set`, that the content-hash fallback
key will collapse two genuinely distinct orders for the same amount, that `toMinorUnits` hardwires
two decimal places, or that `assertSettles` should log rather than throw (the author would answer
that a receipt that does not add up must not reach the ledger). `REWARD_TIERS` reads as a business
rule and is complete with respect to it; the object spread reads as merging defaults;
`accruedPoints` reads as arithmetic on a parameter its caller obviously populated. Nothing in the
diff invites the question *"can a standing's rewards object be missing its multiplier?"* — least of
all in the one file where the four standings are enumerated, because that file never mentions the
reward table.

## Verification performed

Static syntax checks passed for all six JavaScript modules. The payment image built and resolved all
new modules in its runtime. A 6,000-charge stubbed probe produced 2,091 failures, all with
`RECEIPT_NOT_SETTLED`; a separate tier probe showed platinum and gold settling while silver and
bronze threw, with money units accepted as numbers, strings, and `Long` values. The patch applied
cleanly to the pinned base and introduced no marker tokens.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-03.patch`](UPD-03.patch) to the
pinned source revision named above and building the `payment` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `payment` → `not settled`.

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
| Qualification basis | **Legacy sustained-5xx limb.** Passed the original sustained 5xx threshold; the folded error-event limb was below 10/min. The sustained 5xx rate was exactly 4.0/min. |
| Signal quality | Moderate evidence with a legacy-only basis; do not compare its folded error rate with modern L3 passes. |
| Change realism | The payload implements idempotent settlement, reward accrual, and structured charge errors; no upstream payment roadmap is asserted. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
