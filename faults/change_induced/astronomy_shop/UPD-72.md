# UPD-72 — product-catalog: response cloning feeds protobuf text to a JSON decoder

> **SoCC'22 main type:** code · **subtype:** Code dependency
> **Service:** `product-catalog` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-113`. Renumbering changes the current candidate id only.

## What this update ships

The catalog clones a product before response-specific decoration so mutations cannot affect the database object or a later cache entry.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-72.patch` (1 file, +18).

## Where the defect sits

**The clone bridge assumes protobuf text format is JSON because both are textual serializations.**

```go
clone := &pb.Product{}
if err := protojson.Unmarshal([]byte(product.String()), clone); err != nil {
    return nil, fmt.Errorf("catalog response clone cannot decode protobuf text as JSON: %w", err)
}
```

Generated `Product.String()` emits protobuf text beginning with fields such as `id:`. `protojson.Unmarshal` requires JSON syntax, so the formats are incompatible for every returned product.

## What it produced

| | control | injected |
|---|---:|---:|
| protobuf-text clone failure signature rows | **0** | **987** |
| `product-catalog` spans | **2596** | **1616** |
| attributable strict L3 events | — | **746** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-72          0.0    208.2    208.2    149.2    149.2   pass:err     pass:err
```

The strict recount reports 746 attributable L3 events over five minutes, or 149.2
events/min. The L0 total of 1041 rows is shown for auditability and is not the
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
`20260830-135904`, run `UPD-113`. The target failure signature occurred zero times in
6,217 control log rows and produced 987 raw treatment matches.
The incompatibility follows from the generated protobuf `String()` contract and was confirmed by the treatment's `invalid value id` decoder errors.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-72.patch`](UPD-72.patch),
built the `product-catalog` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `catalog response clone cannot decode protobuf text as JSON`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The clone is functional isolation code at the response boundary. The defect is a concrete dependency-format mismatch between protobuf text and `protojson`. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 149.2 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +139.2 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to product-catalog and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
