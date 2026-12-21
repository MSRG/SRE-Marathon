# UPD-17 — frontend: answer a malformed product id without a backend call

> **SoCC'22 main type:** code · **subtype:** Datatype, validation, exception handling
> **Service:** `frontend` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-27`. Renumbering changes the current candidate id only.

## What this update ships

The proposed update validates the fixed product-id shape in the storefront before spending a gRPC
round trip on an obviously malformed value.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-17.patch` (1 file, +9).

## Where the defect sits

One character.

```ts
const PRODUCT_ID = /^[A-Z]{10}$/;
```

The intended rule is ten uppercase alphanumeric characters, but the implemented class permits
letters only. Every product id in the catalog contains a digit:

```
OLJCESPC7Z  66VCHSJNUP  1YMWWN1N4O  L9ECAV7KIM  2ZYFJ3GM2N
0PUK6V6EV0  LS4PSXUNUM  9SIQT8TOJO  6E92ZMYYFZ  HQTGWGPNH4
```

`^[A-Z]{10}$` rejects **ten of ten**. `^[A-Z0-9]{10}$`, which is what was meant, rejects none. There
is no product for which the two behave the same way, so nothing about the change is partially right.

## What it produced

| | control | injected |
|---|---:|---:|
| `MalformedProductId` (frontend) | **0** | **251** |
| `/api/products/*` 5xx per minute | 0.0 | **25.5** |
| `/api/recommendations` 5xx per minute | 0.0 | **0.0** |
| `/api/checkout` 5xx per minute | 0.0 | **0.0** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-17          0.0    50.2    50.2    50.2    50.2   pass:err     pass:err
```

### It fails at the storefront boundary only

This change makes a product unservable in the **storefront route**, before any backend call, so
`/api/products/*` carries all of the failure and nothing else moves. `product-catalog` is not even
disturbed: its logs and span count are unchanged. The topology therefore separates a malformed-id
route regression from a backend catalog failure even when both appear to a shopper as a missing
product page.

## Provenance

The failure was established before the patch was written, by running both regular expressions
against the ten deployed ids: one rejects all, the other rejects none. The load generator's own task
was read to confirm what it sends. Forged and harvested by the pipeline.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-17.patch`](UPD-17.patch) to the
pinned source revision named above and building the `frontend` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `frontend` → `MalformedProductId`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 50.2 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +40.2/min in this window. |
| Change realism | The payload validates the repository's fixed product-id shape at a real frontend boundary; the malformed-id policy is authored. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
