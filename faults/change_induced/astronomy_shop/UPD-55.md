# UPD-55 — recommendation: a protobuf repeated field is passed to a JSON string parser

> **SoCC'22 main type:** code · **subtype:** Code dependency
> **Service:** `recommendation` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-87`. Renumbering changes the current candidate id only.

## What this update ships

Recommendation spans gain the incoming product-id list for request debugging. The implementation
uses a JSON string parser on the protobuf runtime's repeated-field container.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-55.patch` (1 file, +3/-1).

## Where the defect sits

**The instrumentation assumes a serialized JSON dependency contract, but gRPC supplies a protobuf
container.**

```python
span.set_attribute(
    "app.recommendation.request.product_ids",
    json.loads(request.product_ids),
)
```

The deployed protobuf runtime exposes `request.product_ids` as a
`RepeatedScalarFieldContainer`. `json.loads` accepts only text or byte strings and raises before
`get_product_list` or model selection.

## What it produced

| | control | injected |
|---|---:|---:|
| distinct control `ListRecommendations` spans | **29** | — |
| exact terminal `TypeError` rows | **0** | **55** |
| recommendation gRPC-server events | **0** | **55** |
| failed RPCs rendered by frontend | **0** | **55** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-55          0.0    66.0    66.0    33.0    33.0   pass:err     pass:err
```

Folding Python and Node continuation rows reduces 330 attributable L0 rows to 165 events. The
terminal `TypeError` remains an error event here: unlike the ten-character `ValueError` class name,
it is not rewritten by the product-id normalizer. Each failure therefore leaves a recommendation
gRPC record, its terminal `TypeError`, and one frontend event. L3 makes no further reduction because
the retained records are stdout-only. No 5xx or replica-restart evidence was available; authoring
qualification rests on the L3 error-event limb.

## A dependency-boundary contrast

UPD-37 and UPD-55 hold the service, TypeError summary, frontend caller, and three L3 events per
failure fixed:

| artifact | incompatible dependency boundary | failures | L3 |
|---|---|---:|---:|
| [`UPD-37`](UPD-37.md) | scored dictionaries enter set conversion after model fallback | 46 | 27.6/min |
| **UPD-55** | protobuf repeated field enters a JSON parser before model work | **55** | **33.0/min** |

The contrast changes the container contract and catch placement while retaining the observable
Python/Node shape.

## Runtime-name qualification

A local source-tree reproduction used the upb runtime and named the type
`RepeatedScalarContainer`. The measured image uses a different protobuf implementation and names it
`RepeatedScalarFieldContainer`. Only the latter appears in cluster telemetry and only the latter is
registered as the signature; the local type name is not presented as measured.

## Provenance

Measured in one fixed five-minute control/treatment pair in historical harvest round `20260828-210340`,
run `UPD-87`. The deployed signature
`TypeError: the JSON object must be str, bytes or bytearray, not RepeatedScalarFieldContainer`
occurred zero times in 7,069 control log rows and 55 times as a treatment terminal summary. Both
sites updated and remained ready with zero restarts.


## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-55.patch`](UPD-55.patch),
built the `recommendation` image, and confirmed that the patch-introduced literal was present there and absent from
baseline: `recommendation` → `app.recommendation.request.product_ids`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 33.0 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +23.0/min in this window. |
| Change realism | The payload applies a JSON-string parser to the real protobuf repeated field; the representation mismatch is repository-backed. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
