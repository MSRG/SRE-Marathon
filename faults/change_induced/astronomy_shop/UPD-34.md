# UPD-34 — product-reviews: initials from a first and last name nobody has

> **SoCC'22 main type:** code · **subtype:** Datatype, validation, exception handling
> **Service:** `product-reviews` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-57`. Renumbering changes the current candidate id only.

## What this update ships

The authored review-card update derives reviewer initials and records them on the span. It assumes
the stored username contains separate first and last names.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-34.patch` (1 file, +5).

## Where the defect sits

**Reviewers do not have first and last names; they have handles.**

```python
names = row[0].split()
initials = f"{names[0][0]}{names[1][0]}".upper()
```

Every username in the deployed table is a single token:

```
photog_pro   space_artist   gadget_geek   celestial_history
night_walker travel_astro   beginner_astro eclipse_ready
```

`split()` returns a list of one, and `names[1]` is out of range on the first review of every
product. The underscore is what makes it look like two words to a reader and one word to `split`.

## What it produced

| | control | injected |
|---|---:|---:|
| `list index out of range` (frontend) | **0** | **36** |
| error lines (product-reviews) | 19 | **120** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-34          0.0    28.8    28.8    14.4    14.4   pass:err     pass:err
```

## The controlled review group

Both fail every request to this service, at almost the same rate, and they sit at opposite ends of
how much an error can say:

| | signature | what it gives the reader | L3 |
|---|---|---|---:|
| **UPD-34** | `list index out of range` | nothing — not the list, not the index, not the operation | **14.4/min** |
| [`UPD-42`](UPD-42.md) | `tuple index out of range` | only the container type | 14.4/min |
| [`UPD-46`](UPD-46.md) | `list index out of range` | exactly the same text as UPD-34 | 10.4/min |
| [`UPD-59`](UPD-59.md) | `not enough values to unpack (expected 2, got 1)` | the widths, not the field or delimiter | 10.0/min |

UPD-42 holds the service and exact L3 rate fixed while changing a list-shape assumption to a
tuple-width dependency. UPD-46 then creates an
exact service/signature collision with UPD-34 from an inclusive scan bound; only the preceding
normal review rows distinguish them. UPD-59 adds the exact qualification boundary and exposes the two
row widths without naming the description field or delimiter. Together they form a controlled
same-service group analogous to the variants on `getAds`.

## Provenance

The usernames were read out of the deployed table before the patch was written — a query for the
space count per username, which returned zero for every one of them. What made the check worth
running is that `photog_pro` reads as two words; only the query settles that `split()` disagrees.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-34.patch`](UPD-34.patch) to the
pinned source revision named above and building the `product-reviews` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `product-reviews` → `app.product_reviews.initials`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 14.4 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Adequate pass with a +4.4/min measured margin. |
| Change realism | The payload derives initials from real review usernames; the first-and-last-name interpretation is authored. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
