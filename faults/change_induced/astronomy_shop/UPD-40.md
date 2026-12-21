# UPD-40 — ad: session cohorts turn a measured propagation gap into a hard failure

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `ad` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-65`. Renumbering changes the current candidate id only.

## What this update ships

This authored validation scenario models a move from an anonymous fallback cohort to stable cohorts
keyed by `session.id` baggage. The source already contains producer attempts in the browser gateway
and load generator, and the ad service consumes the field when it arrives. The historical ad
control nevertheless received no baggage. The payload removes the fallback and makes that measured
propagation gap fatal.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-40.patch` (1 file, +8/-7).

## Where the defect sits

**The consumer makes an observed propagation gap fatal.**

```java
if (baggage == null || baggage.getEntryValue("session.id") == null) {
  throw new IllegalStateException("ad session cohort requires session.id baggage");
}
```

All 44 historical control calls reached the ad service without `session.id` baggage. This does not
mean that the source has no producer: `Api.gateway.ts` inserts `session.id` into active baggage, and
`locustfile.py` attaches the same key at session start. It means the field did not survive the
measured end-to-end path. The unchecked exception is also outside the method's
`StatusRuntimeException` catch, so gRPC logs it and the frontend renders the failed RPC.

## What it produced

| | control | injected |
|---|---:|---:|
| ad requests without `session.id` | **44** | **44** |
| `IllegalStateException: ad session cohort requires session.id baggage` rows (ad stdout) | **0** | **44** |
| failed ad RPCs rendered by frontend | **0** | **44** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-40          0.0    43.0    44.0    35.2    26.4   pass:err     pass:err
```

The 220 untruncated L1 rows fold to 176 log records when Java and Node continuation lines are
removed. Folding the stdout/OTLP collection paths leaves 132 attributable events in five minutes:
88 on `ad` and 44 on `frontend`. That is one ad framework event and one frontend event per failed
RPC, plus the ad exception record retained from the richer stdout path. No 5xx or replica-restart
evidence was available; the L3 error-event limb is the authoring-qualification evidence.

## The propagation gap

The control window is direct evidence for the incompatible rollout order. Its 44 ad calls each
logged `no baggage found in context`; none carried the new cohort field. Treatment rejected the
same stock path immediately, before feature-flag evaluation or inventory selection. This is an
end-to-end propagation compatibility failure, not evidence that producer code is absent and not a
claim that the cohort rule itself is invalid.

## Provenance

Measured in one fixed five-minute control/treatment pair in historical harvest round `20260828-172419`,
run `UPD-65`. The predicted anchor was absent from control and
appeared in 44 treatment stdout records. Both collection paths were present, so the L3 fold is
available and is the quoted rate.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-40.patch`](UPD-40.patch) to the
pinned source revision named above and building the `ad` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `ad` → `ad session cohort requires session.id baggage`.

The patched workload then received stock traffic during one fixed 300-second treatment window,
paired with one fixed 300-second control window. The observed effect and applicable qualification
basis are reported above. Renumbering did not rebuild or re-measure the unchanged patch.

This record does not provide a current-`main` operational binding. Deployment rollout, recovery,
and current-pin live validation belong to a separate integration change.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and each patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The documented deployed-input predicate was checked before authoring; the target signature was absent from the paired control window. |
| Change realism | The browser gateway and load generator attempt to produce `session.id`, and the ad path consumes it; the historical control proves that the field did not reach the ad boundary before the payload removed its fallback. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 26.4 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +16.4/min in this window. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
