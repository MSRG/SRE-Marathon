# UPD-21 — recommendation: pin a product the catalog no longer carries

> **SoCC'22 main type:** code · **subtype:** Datatype, validation, exception handling
> **Service:** `recommendation` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-38`. Renumbering changes the current candidate id only.

## What this update ships

The proposed update hard-codes a featured product and pins it to the front of every recommendation
row. The patch comment refers to a merchandising sheet, but no such external source is included in
the repository, so this card treats it only as the authored premise.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-21.patch` (1 file, +9).

## Where the defect sits

**The authored feature id is absent from the catalog, and the pin is not written to survive it.**

```python
FEATURED_PRODUCT_ID = "3QRDNMTV8P"
…
prod_list.remove(FEATURED_PRODUCT_ID)
prod_list.insert(0, FEATURED_PRODUCT_ID)
```

The id names a product that was delisted. It is in no recommendation row because it is in no
catalog, so `list.remove` raises `ValueError` on every call. The insert is correct; the remove has
no business being unguarded, and the two failure modes it can hit — a product that is absent
*sometimes* and one that is absent *always* — look identical in the code.

Nothing catches it. `get_product_list` is called straight from `ListRecommendations`, so the
`ValueError` reaches gRPC, which reports `Exception calling application: list.remove(x): x not in
list` to the caller and logs the traceback.

## What it produced

| | control | injected |
|---|---:|---:|
| `list.remove(x): x not in list` (frontend) | **0** | **49** |
| error lines (recommendation) | 0 | **147** |
| failed `ListRecommendations` calls in the window | 0 | **49** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-21          0.0    39.2    39.2    19.6    19.6   pass:err     pass:err
```

L0 halves at L2 because a Python traceback is one event across several lines.

## Provenance

The selected product id was checked against the deployed catalog before authoring and is absent
from every candidate row. That makes the predicate cover the full measured recommendation path.
The prediction was 9.3 failed calls a minute and roughly twice that many attributable L3 events;
the run produced 9.8 failed calls and 19.6 L3 events a minute.

The trigger fraction is the important design variable. Holding the service, signature and fold
ratio fixed while covering every ordinary call is what separates a qualifying event rate from
an artifact and a miss. The corpus keeps both, and the loud claim is made only for this one.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-21.patch`](UPD-21.patch) to the
pinned source revision named above and building the `recommendation` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `recommendation` → `Leading the recommendation row with featured product`.

Each recorded literal was present in the patched image and absent from the baseline image.

Historical qualification used stock traffic in one fixed 300-second control window and one fixed
300-second treatment window. The observed effect and applicable qualification basis are reported
above. Renumbering did not rebuild or re-measure the unchanged patch.

This is evidence for the historical source pin only. It is not a current-`main` rebuild or live
validation, and it is not benchmark certification.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and each patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The documented deployed-input predicate was checked before authoring; the target signature was absent from the paired control window. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 19.6 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Adequate pass with a +9.6/min measured margin. |
| Change realism | The payload implements featured-product pinning, but the featured id and merchandising source are authored and no repository artifact supplies them. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
