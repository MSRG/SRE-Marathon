# UPD-52 — recommendation: URL parsing lands before the catalog address gains a scheme

> **SoCC'22 main type:** configuration · **subtype:** Configuration change
> **Service:** `recommendation` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-82`. Renumbering changes the current candidate id only.

## What this update ships

This authored configuration-contract scenario validates the product-catalog endpoint in URL form
before the deployment-side value migrates from its existing gRPC host-and-port form.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-52.patch` (1 file, +4).

## Where the defect sits

**The parser's accepted configuration grammar changes before the producer value does.**

```python
catalog_url = urlparse(catalog_addr)
if catalog_url.hostname is None:
    raise ValueError("PRODUCT_CATALOG_ADDR has no URL host")
```

Both live deployments set `PRODUCT_CATALOG_ADDR=product-catalog:8080`. `urlparse` interprets
`product-catalog` as a scheme and `8080` as a path, leaving `hostname` unset. The request raises
before `get_product_list` and before any model work.

The same `catalog_addr` value is passed to `grpc.insecure_channel`, so the configuration has an
actual connection consumer; the defect is the validator changing its accepted grammar first.

## What it produced

| | control | injected |
|---|---:|---:|
| distinct control `ListRecommendations` spans | **40** | — |
| exact terminal `ValueError` rows | **0** | **44** |
| recommendation gRPC-server events | **0** | **44** |
| failed RPCs rendered by frontend | **0** | **44** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-52          0.0    35.2    35.2    17.6    17.6   pass:err     pass:err
```

Folding Python and Node continuation rows reduces 176 attributable L0 rows to 88 events. L3 makes
no further reduction because the retained exception records are stdout-only: one recommendation
gRPC-server event and one frontend event per failure. No 5xx or replica-restart evidence was
available; the L3 error-event limb is the authoring-qualification evidence.

The 44 raw terminal `ValueError` rows are not a third counted event. The classifier's
case-insensitive ten-character product-id normalization rewrites `ValueError` to `*`, after which
the terminal row no longer matches `ERRORISH`. The exact raw signature remains registered below;
the quoted rate follows the existing classifier.

## The configuration boundary was checked live

The literal address was read from both deployed recommendation specifications before measurement.
The same Python parser used by the service returned `hostname=None` for that value and a host for
`http://product-catalog:8080`. The control signature was zero, so this result measures the deployed
address grammar rather than a source-manifest assumption.

## Provenance

Measured in one fixed five-minute control/treatment pair in historical harvest round `20260828-210340`,
run `UPD-82`. The injection gate reported both sites updated and
ready with zero restarts. The target string occurred zero times in 5,611 control log rows and 220
times across treatment's primary, continuation, source, and terminal rows; after event folding,
only the 44 recommendation and 44 frontend records count.


## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-52.patch`](UPD-52.patch),
built the `recommendation` image, and confirmed that the patch-introduced literal was present there and absent from
baseline: `recommendation` → `PRODUCT_CATALOG_ADDR has no URL host`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window, paired with one fixed 300-second control window. The observed effect and
applicable qualification basis are reported above and belong only to that build and window pair.
Renumbering did not rebuild or re-measure the unchanged patch.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and each patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The documented deployed-input predicate was checked before authoring; the target signature was absent from the paired control window. |
| Change realism | `PRODUCT_CATALOG_ADDR` is consumed by the gRPC channel, while the measured deployment still supplied host-and-port syntax. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 17.6 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Adequate pass with a +7.6/min measured margin. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
