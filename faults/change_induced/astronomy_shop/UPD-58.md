# UPD-58 — frontend: Fetch Headers access lands on a Node request object

> **SoCC'22 main type:** code · **subtype:** Code dependency
> **Service:** `frontend` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-90`. Renumbering changes the current candidate id only.

## What this update ships

Request telemetry starts recording the user agent through the Fetch `Headers` interface. The
frontend still receives a Next.js API request whose headers use Node's plain-object contract.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-58.patch` (1 file, +4).

## Where the defect sits

**A type assertion claims an interface migration that did not happen at runtime.**

```ts
const webHeaders = request.headers as unknown as { get(name: string): string | null };
const userAgent = webHeaders.get('user-agent') ?? '';
span.setAttribute('http.request.user_agent', userAgent);
```

`request.headers` is an `IncomingHttpHeaders` object with lower-case properties, not a Fetch
`Headers` instance. The assertion changes only TypeScript's view of the value. Its runtime `get`
member is undefined, so the production bundle throws `TypeError: o.headers.get is not a function`
before every route handler.

## What it produced

| | control | injected |
|---|---:|---:|
| `TypeError: o.headers.get is not a function` rows | **0** | **666** |
| business services present in control traces but absent in treatment | — | **11** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-58          0.0   133.2   133.2   133.2   133.2   pass:err     pass:err
```

Each failed request contributes one frontend stdout event, so all four counting layers agree at
666 events in five minutes. One treatment-only checkout/Kafka broken-pipe row was outside the
registered frontend attribution set and was excluded. No 5xx or replica-restart evidence was
available; the L3 error-event limb is the authoring-qualification evidence.

The treatment trace summary has no `accounting`, `ad`, `checkout`, `currency`, `email`,
`fraud-detection`, `product-catalog`, `product-reviews`, `quote`, `recommendation`, or `shipping`.
Those services are not shown to have failed: the middleware exception prevents calls from reaching
them. Cart and payment retain residual rows, so they are not included in the disappearance claim.

The failure is an interface-dependency regression at the middleware boundary: Fetch-style
`Headers.get()` lands on the plain Node header object used by every request. Its 133.2/min result is
from one paired window; repeated-seed variance was not measured.

## Provenance

Measured in one fixed five-minute control/treatment pair in historical harvest round `20260828-210340`,
run `UPD-90`. The baseline request shape was inspected before
authoring and exposed header properties but no `get` method. The target signature occurred zero
times in 6,414 control log rows. The injection gate reported both sites ready, and all 666
attributable treatment events came from frontend stdout.


## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-58.patch`](UPD-58.patch),
built the `frontend` image, and confirmed that the patch-introduced literal was present there and absent from
baseline: `frontend` → `http.request.user_agent`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 133.2 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +123.2/min in this window. |
| Change realism | The payload applies Fetch `Headers` access to the real middleware request before the Node request object migrates. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
