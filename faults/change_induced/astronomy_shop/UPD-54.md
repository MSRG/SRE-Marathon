# UPD-54 — frontend: an exact media-type gate rejects the stock wildcard client

> **SoCC'22 main type:** code · **subtype:** Datatype, validation, exception handling
> **Service:** `frontend` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-86`. Renumbering changes the current candidate id only.

## What this update ships

This authored compatibility scenario makes JSON-compatible `Accept` negotiation a precondition for
frontend API handlers before wildcard clients migrate. The implementation mistakes one exact
header value for the complete media-negotiation contract.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-54.patch` (1 file, +5).

## Where the defect sits

**Exact string equality is used where HTTP media-type compatibility is required.**

```ts
const acceptedMediaType = request.headers.accept ?? '';
if (acceptedMediaType !== 'application/json') {
  throw new TypeError('frontend request does not accept application/json');
}
```

The deployed load generator's Requests session sends `Accept: */*`, which explicitly permits a JSON
response but is not byte-equal to `application/json`. The middleware throws before every API
handler and business backend.

Although the patch comment frames the check as telemetry eligibility, the payload gates the entire
API handler. This card reports that actual admission behavior rather than a telemetry-only effect.

## What it produced

| | control | injected |
|---|---:|---:|
| exact frontend `TypeError` events | **0** | **630** |
| business services absent from steady treatment traces | — | **11** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-54          0.0   126.0   126.0   126.0   126.0   pass:err     pass:err
```

Each failed request contributes one frontend stdout event, so all four counting layers agree at
630 events in five minutes. No 5xx or replica-restart evidence was available; the L3 error-event
limb is the authoring-qualification evidence.

The steady treatment trace summary loses `accounting`, `ad`, `checkout`, `currency`, `email`,
`fraud-detection`, `product-catalog`, `product-reviews`, `quote`, `recommendation`, and `shipping`.
Those services were not observed on the treatment call path; the validation exception prevents
calls from reaching them, but their health was not established by this window.

## A measured point in the middleware control set

The file, request placement, one-event rendering, and eleven-service blast radius match the other
full-request variants:

| artifact | invalid operation or rule | L3 |
|---|---|---:|
| [`UPD-23`](UPD-23.md) | trim an unset release variable | 113.2/min |
| [`UPD-33`](UPD-33.md) | serialise a circular request | 130.8/min |
| [`UPD-35`](UPD-35.md) | index a failed versioned-route match | 110.4/min |
| [`UPD-38`](UPD-38.md) | split an absent language header | 116.8/min |
| [`UPD-43`](UPD-43.md) | trim an absent client-build header | 119.6/min |
| [`UPD-49`](UPD-49.md) | parse a bind address as an absolute URL | 117.8/min |
| **UPD-54** | reject the compatible `*/*` media range | **126.0/min** |
| [`UPD-58`](UPD-58.md) | call `get` on a plain header object | 133.2/min |

The observed rate differences are consistent with differing request counts in these single
windows; repeated-seed variance was not measured. This variant changes validation semantics while
preserving where and how the failure is observed.

## Provenance

Measured in one fixed five-minute control/treatment pair in historical harvest round `20260828-210340`,
run `UPD-86`. The running load-generator dependency reported its
default `Accept` header as `*/*` before measurement. The target signature occurred zero times in
6,820 control log rows. The injection gate reported both sites updated and ready with zero
restarts; all 630 treatment signatures came from frontend stdout.


## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-54.patch`](UPD-54.patch),
built the `frontend` image, and confirmed that the patch-introduced literal was present there and absent from
baseline: `frontend` → `frontend request does not accept application/json`.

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
| Change realism | `Accept` is consumed at the real API middleware boundary, and the payload rejects the whole handler rather than selectively enabling telemetry. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 126.0 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +116.0/min in this window. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
