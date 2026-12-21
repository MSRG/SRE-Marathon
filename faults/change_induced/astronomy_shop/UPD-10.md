# UPD-10 — shipping: charge a destination surcharge on top of the base quote

> **SoCC'22 main type:** code · **subtype:** Flags and constants
> **Service:** `shipping` · **Carrier:** image (module default + `ENV`)
> **Origin:** authored through `problems/tools/autopatch`, then measured by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-11`. Renumbering changes the current candidate id only.

## What this update ships

The existing quote path did not vary its base quote by destination. The proposed update adds a
destination surcharge card:

1. **A surcharge table**, a percentage added to the base quote the quote service returns, loaded
   from `SHIPPING_SURCHARGE_TABLE` so rates can be revised without a release. The built-in default
   is the card embedded by this authored update:
   `US:0,CA:12,MX:15,GB:22,DE:22,FR:22,JP:28,AU:31`.
2. **A refusal for destinations the card does not cover.** Quoting an uncovered destination at the
   domestic rate violates the proposed card's contract, so `/get-quote` fails with
   `FAILED_PRECONDITION`.
3. **The destination threaded through** from the request to the quote path, which previously took
   only an item count.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-10.patch` (3 files, +59 / −2).

## Where the defect sits

The rate card is keyed by **ISO country code**. The value that reaches it is not one.

```rust
const DEFAULT_SURCHARGE_TABLE: &str = "US:0,CA:12,MX:15,...";   // ISO codes
...
let country = req.address.as_ref().map(|a| a.country.clone())
                         .unwrap_or_else(|| "US".to_string());  // whatever the caller sent
```

The table expects ISO codes, while the request path performs no normalization or validation before
lookup. The historical run observed an empty country value at this seam. It did not establish which
upstream mapping produced that empty value, so this card does not claim a specific
long-name-versus-code mechanism.

The `unwrap_or_else(|| "US")` applies only when the whole address is absent. It does not protect a
present address whose country field is empty or otherwise outside the card's key format.

## What it produced

Two-site cluster, five-minute control and treatment windows, both active namespaces:

| | control | injected |
|---|---:|---:|
| `no rate card entry for destination` (shipping) | **0** | **27** |
| `INTERNAL` (frontend) | 0 | 27 |
| `/api/checkout` 5xx per minute | 0.00 | 3.95 |

**27 of the 28 quote calls in the window were refused** — one quote was served. The fault fires
essentially every time it is reached.

### It clears the hard-failure bar

Judged by `problems/tools/qualify.py`, the same function every other artifact is judged by:

```
loud=True   new error lines 16.2/min (81 in 5m) (shipping x27, frontend x27)
```

against a bar of 10 per minute. The count is over the mutated service **and its direct downstream**,
which is what `hard_failure` means by its `expects` argument and what every generated fault's
evidence line already does — `GEN-F05` breaks a `product-reviews` address and counts `frontend x54`.

It survives every stricter count the corpus can compute. `problems/tools/recount_events.py` re-counts
the error-line limb at four layers, and the verdict does not move:

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-10          0.0    16.2    16.2    10.8    10.8   pass:err     pass:err
```

`L2` folds the multi-line renderings — the frontend's 54 rows are 27 errors of two lines each —
and still leaves 10.8/min. `L3` folds dual
collection, and it is equal to `L2` because there is none to fold here: `shipping` reaches the log
store only through OTLP and `frontend` only through stdout, so no record is counted twice. The
margin at the strictest layer is thin, 10.8 against 10, and the document says so rather than
quoting the L0 figure alone.

The `/api/checkout` figure above is from the per-endpoint substitute channel, not from the bar's 5xx
arm. That arm reads frontend-proxy access logs, which this substrate does not emit, so it scores
zero for every artifact here and the bar rests on the log arm alone.

The rate is nonetheless bounded by the workload rather than by the defect: `/get-quote` is reached
once per checkout, and checkout runs at roughly 5–6 per minute, so a five-minute window cannot hold
more than about thirty refusals however reliably the defect fires. Compared with artifacts sitting
on the product-browsing path, this one is quiet — but it is over the line, not under it.

### Its wording overlaps UPD-07's, and the service is what separates them

`UPD-07` puts `Pricing error, refusing to quote: QUOTE_RATE_CARD priced 6 items at 0.00 …` on
`quote`. This one puts `refusing to quote: no rate card entry for destination` on `shipping`. Both
contain `refusing to quote`, both say *rate card*, and `quote` and `shipping` are neighbours on the
same shipping-cost path.

The signature that identifies this artifact is therefore the pair — `shipping` **and**
`no rate card entry for destination` — never the string alone, which is how the corpus's signature
table is keyed. Recorded here rather than left to be discovered during a run: two artifacts whose
symptoms read alike on adjacent services is realistic, and it is only a problem if nobody wrote it
down.

### One thing measured and not explained

The refusal message renders as `refusing to quote: no rate card entry for destination` with **no
country name**, so the value reaching the rate card is an empty string rather than the
`United States` the load generator's fixture carries. An absent address would have taken the
`unwrap_or_else` branch and been quoted domestically, so the address is present and its `country`
field is empty by the time `shipping` deserialises it. Where it is emptied — the frontend's
pass-through cast, the gRPC client's field mapping, or checkout's own marshalling — has not been
established. The defect fires either way, since neither `""` nor `United States` is an ISO code, but
the document should not claim the mechanism is a long-name-versus-code mismatch until that is
settled.

## Provenance

Authored against the corpus rather than by hand: the five `base_problems/CODE-*` artifacts supplied
the defect concept and four `update_patches/UPD-*` artifacts supplied the shape. It then passed the
same gates every artifact does — `git apply --check`, a real Rust rebuild (`Compiling shipping`, not
a cache hit), an anchor grep proving both strings reached the built image, injection into both sites,
and a control window that held zero of the signature.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-10.patch`](UPD-10.patch) to the
pinned source revision named above and building the `shipping` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `shipping` → `no rate card entry for destination`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 10.8 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Thin pass with a +0.8/min measured margin. |
| Change realism | The payload threads destination through the quote path and implements a configurable surcharge card; the card contents and uncovered-destination policy are authored. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
