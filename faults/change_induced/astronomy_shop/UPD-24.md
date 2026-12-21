# UPD-24 — frontend: a deadline written as a duration

> **SoCC'22 main type:** code · **subtype:** Datatype, validation, exception handling
> **Service:** `frontend` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-41`. Renumbering changes the current candidate id only.

## What this update ships

A slow catalog could hold a storefront request open for as long as it liked, because the catalog
calls carried no deadline. This update gives them one, and makes it tunable.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-24.patch` (1 file, +11 / −4).

## Where the defect sits

**grpc-js reads a deadline as a date, and this one is a duration.**

```ts
const { PRODUCT_CATALOG_ADDR = '', PRODUCT_CATALOG_DEADLINE_MS = '500' } = process.env;
const catalogDeadline = Number(PRODUCT_CATALOG_DEADLINE_MS);
…
client.getProduct({ id }, new Metadata(), { deadline: catalogDeadline }, …)
```

`CallOptions.deadline` is a `Date` or a count of milliseconds **since the epoch**, not a timeout from
now. Five hundred means half a second past January 1970, so every call is fifty-six years late
before it is sent.

The naming carries the mistake: `PRODUCT_CATALOG_DEADLINE_MS` reads as "how many milliseconds may
this take", which is a timeout. The parameter is a deadline. Both are measured in milliseconds and
only one of them is relative.

## What it produced

| | control | injected |
|---|---:|---:|
| `DEADLINE_EXCEEDED: Deadline exceeded after 0.001s` (frontend) | **0** | **147** |
| frontend error lines in the window | 0 | **612** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-24          0.0    92.8   121.2    60.6    60.6   pass:err     pass:err
```

**The elapsed time in the message is the trap.** `Deadline exceeded after 0.001s` reads as a call
that was given a millisecond and used it. It was given none: grpc-js reports how long the attempt
took, not how long it was allowed, and the attempt failed the moment it started. Anyone chasing a
one-millisecond timeout will go looking for a slow catalog, and the catalog is idle and healthy.

This is the same fan-out `UPD-24` exercises — product detail, recommendations and checkout all reach
the catalog through this one gateway — arrived at from the opposite direction. There the shared
helper refused to run; here it runs and every call it makes is stillborn.

## Provenance

The 4-argument overload was read out of the generated client before the patch was written, so the
`Metadata` positional was known to be required and the change compiles rather than merely applying.
The rate followed from the same fan-out as UPD-24 and needed no new estimate.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-24.patch`](UPD-24.patch) to the
pinned source revision named above and building the `frontend` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `frontend` → `PRODUCT_CATALOG_DEADLINE_MS`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 60.6 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +50.6/min in this window. |
| Change realism | The payload uses the real generated client overload and request path; the duration representation and telemetry policy are authored. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
