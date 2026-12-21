# UPD-20 — frontend: required currency breaks the direct-client default path

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `frontend` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-34`. Renumbering changes the current candidate id only.

## What this update ships

The browser gateway supplies its selected currency, while a direct API client may omit the query
value and rely on the pricing helper's default. The proposed update replaces that fallback with a
required-currency precondition to prevent a price/label mismatch. The historical run exercised the
direct stock client and did not measure such a mismatch before the change.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-20.patch` (1 file, +8 / −3).

## Where the defect sits

**The precondition is new; the direct stock client still relies on omission.**

```ts
async getProductPrice(price: Money, currencyCode: string) {
  if (!currencyCode) {
    throw new Error('UnpricedCurrency: a product price must name a currency');
  }
  return currencyCode !== defaultCurrencyCode ? await CurrencyGateway.convert(price, currencyCode) : price;
}
```

The browser `ApiGateway` includes `currencyCode` in its requests. The five API routes also accept
direct callers, and each turns an absent query value into an empty string before calling the
service. `getProduct(id, currencyCode = 'USD')` falls back to `'USD'` only when the argument is
`undefined`:

```ts
const { currencyCode = '' } = query;                                   // in five route handlers
… ProductCatalogService.getProduct(productId, currencyCode as string);  // passes '' explicitly
```

An explicitly passed empty string is not `undefined`, so the helper default is dead on the omitted-
query path. The new guard therefore sees an empty currency on every measured stock call, not on
every possible browser call.

**Why this artifact is worth more than its blast radius.** The defect is one line in
`ProductCatalog.service.ts`, and five route handlers import it:

```
/api/products/[productId]   product detail          live
/api/recommendations        four products per call  live
/api/checkout               one per order line      live
/api/cart                   only for a non-empty cart, which the stock client never reads
/api/products               product list
```

So the symptom surfaces on unrelated-looking routes at once, and none of them contains the fault. A
reader working route by route finds three separate breakages; the fault is the dependency they
share.

## What it produced

| | control | injected |
|---|---:|---:|
| `UnpricedCurrency: a product price must name a currency` (frontend) | **0** | **303** |
| frontend log lines in the window | 0 | **2121** |
| `llm` log lines | 176 | 77 |
| `accounting` log lines | 48 | 27 |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-20          0.0    60.8    60.8    60.8    60.8   pass:err     pass:err
```

All four layers agree, because a thrown `Error` in the Next.js handler logs as a single line — there
are no continuations to fold and no second collection path to deduplicate. The measured L3 rate in
this window is 60.8/min.

The two *falling* counters are the interesting evidence. `llm` and `accounting` log less during the
injection than during the control, because the requests that would have reached them fail in the
frontend first. A service going quiet is as much a symptom as one going loud.

## Provenance

Every route call site was read before the patch was written, and all five were confirmed to pass
`currencyCode as string` after defaulting an omitted query value to the empty string. A second source
pass confirmed that the browser gateway names a currency, while the historical load generator does
not. The rate was estimated from the load generator's task weights at about 90 failures a minute;
the run produced 60.6. The estimate was high, and for once that did not matter.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-20.patch`](UPD-20.patch) to the
pinned source revision named above and building the `frontend` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `frontend` → `UnpricedCurrency`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 60.8 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +50.8/min in this window. |
| Change realism | The browser gateway supplies a selected currency, while direct stock calls omit it and rely on the helper default; the payload removes that backward-compatible path. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
