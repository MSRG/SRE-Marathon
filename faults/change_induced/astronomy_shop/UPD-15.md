# UPD-15 — product-catalog: return an absolute image URL

> **SoCC'22 main type:** configuration · **subtype:** Configuration sync
> **Service:** `product-catalog` · **Carrier:** image + `ENV`
> **Origin:** authored through `problems/tools/autopatch`, then measured by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-22`. Renumbering changes the current candidate id only.

## What this update ships

The catalog currently returns a bare filename such as `TheCometBook.jpg`. The proposed update
models a rollout in which clients require an absolute URL, built from a deployment-supplied base:

```go
base := os.Getenv("IMAGE_BASE_URL")
if base == "" {
    return "", fmt.Errorf("no IMAGE_BASE_URL is configured, so product %s has no resolvable image", id)
}
```

Base: `astronomy-shop` at `22814263`. Patch: `UPD-15.patch` (1 file, +24).

## Where the defect sits

The image ships and the configuration does not.

The authored rollout expects `IMAGE_BASE_URL` to be supplied separately from the service image.
The historical deployment used for qualification did not set it — checked before the patch was
written — so the base is empty on every call, for every product.

Under the proposed contract the service refuses to return a relative path. The defect is the
rollout-order mismatch: the image enforces that contract before the required configuration is
present.

## What it produced

| | control | injected |
|---|---:|---:|
| `has no resolvable image` (frontend) | **0** | **590** |
| `/api/products/*` 5xx per minute | 0.0 | **28.1** |
| `/api/recommendations` 5xx per minute | 0.0 | 5.7 |
| `/api/checkout` 5xx per minute | 0.0 | 3.1 |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-15          0.0   157.6   157.6   153.0   153.0   pass:err     pass:err
```

The strictest count in this window is 153.0/min, fifteen times the 10.0/min authoring threshold.
Every product is unservable, so every path that resolves a product fails with it.

## Provenance

The predicate needed no catalog check — it rejects everything — but the premise did, and it was
checked: `IMAGE_BASE_URL` appears in no Deployment in either active namespace. It then passed
`git apply --check`, a real Go build, an anchor grep that also fails correctly against the unpatched
image, injection into both sites, and a control window that held zero of the signature.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-15.patch`](UPD-15.patch) to the
pinned source revision named above and building the `product-catalog` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `product-catalog` → `has no resolvable image`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 153.0 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +143.0/min in this window. |
| Change realism | The payload implements absolute-picture production, but the authoring source has no corresponding client migration and the deployment supplies no `IMAGE_BASE_URL`. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
