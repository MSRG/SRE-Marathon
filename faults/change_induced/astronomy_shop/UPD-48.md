# UPD-48 — recommendation: preview position assumes a sixth item in a five-item list

> **SoCC'22 main type:** code · **subtype:** Flags and constants
> **Service:** `recommendation` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-78`. Renumbering changes the current candidate id only.

## What this update ships

Recommendation spans gain a preview-product attribute for release debugging. The preview position
is fixed at index five, although the ranker returns at most five products.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-48.patch` (1 file, +2).

## Where the defect sits

**The observability constant names a sixth element in a five-element result.**

```python
preview_position = 5
span.set_attribute("app.recommendation.preview_product", prod_list[preview_position])
```

The access happens after `get_product_list`, so the model work completes before telemetry
instrumentation raises `IndexError`. The normal response log and the remaining span attributes are
never reached on the patched pod.

## What it produced

| | control | injected |
|---|---:|---:|
| normal returned-list records | **42** | **2** from the retiring baseline pod |
| returned lists whose length was exactly five | **42 / 42** | **2 / 2** |
| patched-pod `IndexError` failures | **0** | **46** |
| failed RPCs rendered by frontend | **0** | **46** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-48          0.0    36.8    36.8    18.4    18.4   pass:err     pass:err
```

Folding the Python and Node renderings reduces 184 attributable L0 rows to 92 events. L3 makes no
further reduction because the retained records are stdout-only: one recommendation gRPC-server
event and one frontend event per patched failure. No 5xx or replica-restart evidence was available;
the L3 error-event limb is the authoring-qualification evidence.

The 46 raw terminal `IndexError` rows are part of the recommendation exception rendering, not a
third event. The classifier's case-insensitive ten-character product-id normalization also rewrites
`IndexError` to `*`, after which the terminal row no longer matches `ERRORISH`. The exact raw
signature remains registered below; the quoted rate follows the existing classifier.

## The constant is contradicted by deployed output

All 42 parseable control response messages carried lists of exactly five product ids. The failure
is therefore not inferred from a generated share table or from the source-level cap alone: the
deployed service's own output contradicts index five in every observed control response. Treatment
then produced 46 exact terminal `IndexError: list index out of range` rows on the patched pod, while
none appeared in control.

## Provenance

Measured in one fixed five-minute control/treatment pair in historical harvest round `20260828-210340`,
run `UPD-78`. The exact terminal signature was absent from control
and appeared 46 times in treatment. The two treatment-window normal response records came from the
retired baseline pod during the first seventeen seconds, not from the patched pod.


## Historical authoring validation

At historical authoring pin `22814263`, the pipeline applied [`UPD-48.patch`](UPD-48.patch),
built the `recommendation` image, and confirmed that the patch-introduced literal was present there and absent from
baseline: `recommendation` → `app.recommendation.preview_product`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 18.4 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Adequate pass with a +8.4/min measured margin. |
| Change realism | The payload reads the real recommendation result list; the sixth-position preview policy is authored. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
