# UPD-45 — recommendation: user cohorts become mandatory on the direct-client path

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `recommendation` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-73`. Renumbering changes the current candidate id only.

## What this update ships

This authored compatibility scenario makes a non-empty cohort identity a precondition for
personalized ranking. The browser gateway supplies its session user id, while the direct stock
client omits the `sessionId` query value. The new guard breaks that backward-compatible path.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-45.patch` (1 file, +3).

## Where the defect sits

**The identity contract is enforced on a mixed-client boundary without compatibility.**

```python
if not request.user_id:
    raise ValueError("recommendation request has no user cohort")
```

The model path passes `user_id` to `model_server.get_recommendations`, so the field has an actual
ranking consumer. The browser `ApiGateway` supplies `SessionGateway.userId` as `sessionId`; the API
route forwards that value as `user_id`. The historical load generator calls the route directly
without that query value. Every measured stock request therefore leaves it empty, and the new guard
raises before the ranker and before the normal model-selection log.

## What it produced

| | control | injected |
|---|---:|---:|
| observed recommendation calls | **43** | **60** |
| calls completed by the retiring baseline pod | **43** | **4** |
| patched-pod cohort failures | **0** | **56** |
| failed RPCs rendered by frontend | **0** | **56** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-45          0.0    44.8    44.8    22.4    22.4   pass:err     pass:err
```

Folding Python and Node continuation rows reduces 224 attributable L0 rows to 112 events. L3 makes
no further reduction because the retained exception records are stdout-only: one recommendation
gRPC-server event and one frontend event per patched failure. No 5xx or replica-restart evidence
was available; the L3 error-event limb is the authoring-qualification evidence.

The 56 raw terminal `ValueError` records are not a third counted event. The classifier's
case-insensitive ten-character product-id normalization rewrites `ValueError` to `*`, after which it
no longer matches `ERRORISH`. The signature remains present in raw telemetry and is registered
below; the quoted rate follows the existing classifier.

The browser path has a conforming identity producer, while the measured direct client omitted the
field. That source-backed mixed-client boundary is why this candidate remains content-bearing; the
single measured window does not establish repeated-seed variance.

## Provenance

Measured in one fixed five-minute control/treatment pair in historical harvest round `20260828-185453`,
run `UPD-73`. All 43 control model-selection logs carried an empty
user value. The exact raw `ValueError` was absent from control and appeared 56 times in treatment.


## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-45.patch`](UPD-45.patch),
built the `recommendation` image, and confirmed that the patch-introduced literal was present there and absent from
baseline: `recommendation` → `recommendation request has no user cohort`.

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
| Change realism | `user_id` is consumed by the model recommendation call and supplied by the browser gateway, while the measured direct stock requests omitted it. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 22.4 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +12.4/min in this window. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
