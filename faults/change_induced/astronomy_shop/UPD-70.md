# UPD-70 — product-reviews: verified-review badges expect email addresses in a handle field

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `product-reviews` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline

> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-111`. Renumbering changes the current candidate id only.

## What this update ships

Review cards derive a display name and verification domain from the stored reviewer identity. The decorated name is logged and returned in the existing protobuf field.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-70.patch` (1 file, +10/-2).

## Where the defect sits

**The badge reader expects `<name>@<domain>` before reviewer handles migrate to email-shaped identities.**

```python
reviewer_name, email_domain = row[0].rsplit('@', 1)
display_name = f"{reviewer_name} (verified via {email_domain})"
```

The deployed review table contains handles such as `stargazer_mike`, `nightskylover`, and `bookworm_astro`. None of the 50 usernames contains `@`, so unpacking fails on the first row returned for an affected request.

## What it produced

| | control | injected |
|---|---:|---:|
| reviewer-domain failure signature rows | **0** | **102** |
| `product-reviews` spans | **231** | **369** |
| attributable strict L3 events | — | **85** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-70          0.0     19.2     27.2     20.4     17.0   pass:err     pass:err   [L0 CAPPED]
```

The strict recount reports 85 attributable L3 events over five minutes, or 17.0
events/min. The L0 total of 96 rows is shown for auditability and is not the
qualification count. No 5xx or replica-restart evidence was available on this fork; the strict L3
error-event limb is the qualification evidence.
Attribution retained only product-reviews and direct frontend-consumer error families.

## Controlled comparison role

This candidate belongs to the review-card transformation group. The Python service, five-row review result, stock caller, and frontend propagation path are held fixed while the new card operation changes.

The rate difference from related candidates is a single-window observation. Repeated-seed
variance was not measured.

## Provenance

Measured in one valid fixed five-minute control/treatment pair in historical harvest round
`20260830-135904`, run `UPD-111`. The target failure signature occurred zero times in
6,786 control log rows and produced 102 raw treatment matches.
The trigger check covered all 50 inserted review usernames, not a sample from one product.

## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-70.patch`](UPD-70.patch),
built the `product-reviews` image, and confirmed that the patch-introduced literal was present there
and absent from baseline: `reviewer badge cannot derive email domain from handle`.

The workload running that historical image received stock traffic in one fixed 300-second
treatment window paired with one fixed 300-second control window. Renumbering did not alter the
patch bytes or re-label the historical telemetry directory.

This historical build and window pair do not provide current-pin or current-`main` live validation.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and the patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The stock-input predicate was checked against deployed data before measurement; the target failure signature was absent from the paired control. |
| Change realism | The payload implements reviewer-name decoration on the real row field. The email-identity premise is authored and no account or review-row migration supplies it. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 17.0 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Measured margin of +7.0 events/min in this window; no robustness or variance claim is made. |
| Attribution | Restricted to product-reviews and direct frontend-consumer error families; unrelated control/treatment contaminants were excluded. |
| Measurement breadth | One valid 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
