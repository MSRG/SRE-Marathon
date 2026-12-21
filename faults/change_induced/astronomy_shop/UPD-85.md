# UPD-85 — product-catalog: image metadata loading expects storefront assets in the service image

> **SoCC'22 main type:** code · **subtype:** Code dependency
> **Service:** `product-catalog` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-126`. Renumbering changes the current candidate id only.

## What this update ships

The catalog reads image dimensions and appends width and height parameters to the picture returned by `GetProduct`.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-85.patch` (1 file, +28).

## Where the defect sits

**The backend opens a storefront asset path that its final container image never copies.**

```go
assetPath := filepath.Join("/static/products", product.Picture)
asset, err := os.Open(assetPath)
```

Catalog rows contain filenames, but the product-catalog Dockerfile copies only the compiled executable into its distroless final image. `/static/products/<filename>` is absent for every product.

## What it produced

| | control | injected |
|---|---:|---:|
| missing storefront-asset signature rows | **0** | **1065** |
| `product-catalog` spans | **2628** | **1416** |
| attributable strict L3 events | — | **797** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-85          0.0    105.8    227.4    159.4    159.4   pass:err     pass:err   [L0 CAPPED]
```

The strict recount reports 797 attributable L3 events over five minutes, or 159.4
events/min. The L0 total of 529 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only product-catalog and direct frontend-consumer error families.

The steady treatment trace summary no longer contained `accounting`, `currency`, `email`, `fraud-detection`, `quote`, and `shipping`. This is a call-path observation, not evidence that those services were unhealthy.

## Controlled comparison role

This candidate belongs to the product-catalog response-transformation group. The source file, `GetProduct` boundary, stock product row, Go rendering, and direct frontend consumer are held fixed while the incompatible transformation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-126`. The target failure signature occurred zero times in
6,922 control log rows and produced 1065 raw treatment matches.
The final image stage and all ten picture filenames were inspected before authoring; no asset copy exists in that Dockerfile.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-85.patch`](UPD-85.patch),
built the `product-catalog` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `catalog image metadata cannot open storefront asset`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements image metadata enrichment. The regression is a real image-content dependency omitted from the service build rather than an admission rule. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 159.4 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +149.4 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to product-catalog and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
