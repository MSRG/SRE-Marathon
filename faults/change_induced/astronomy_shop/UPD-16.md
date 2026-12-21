# UPD-16 — cart: stamp the stored cart with its format version

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility
> **Service:** `cart` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, then measured by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-24`. Renumbering changes the current candidate id only.

## What this update ships

A cart is stored as bare protobuf bytes with nothing to say which shape they are in. A later change
to that shape would have to guess at what is already in the store. This update stamps each stored
cart with a one-byte format version, and strips it on read.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-16.patch` (1 file, +23 / −2).

## Where the defect sits

**The store has two read paths and the change reached one of them.**

```
line 177  AddItemAsync   HashSetAsync(... Stamp(cart.ToByteArray()))   writes the stamp
line 248  GetCartAsync   ParseFrom(stored.AsSpan(1).ToArray())         strips the stamp
line 165  AddItemAsync   ParseFrom(value)                              does not
```

`AddItemAsync` reads the existing cart before appending to it, and that read was never touched. So
the first add to a cart succeeds and stamps it; **the second add reads its own stamp as protobuf**
and fails. Anyone who has migrated a stored format recognises this: the write path and the obvious
read path are the ones you change, and the second reader is the one you find in production.

### The defensive branch never runs

The patch also carries a version check in `GetCartAsync` that logs
`written in an unknown format`, and it fires **zero** times. The other reader throws first, and it
throws a protobuf error rather than a format error, so the check written to make this legible is
exactly the thing that never gets the chance. That is worth keeping rather than tidying away.

The historical image check used `written in an unknown format` only as a patch-introduced literal.
It proves payload identity, not runtime activation; the observed signature is the protobuf/storage
failure reported below.

## What it produced

| | control | injected |
|---|---:|---:|
| `Can't access cart storage` (cart, frontend) | **0** | **111** |
| `InvalidProtocolBufferException` in `InternalMergeFrom` | 0 | 37 |
| `written in an unknown format` (the check) | 0 | **0** |
| `/api/cart` 5xx per minute | 0.0 | **5.3** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-16          0.0    29.6    29.6    14.8    14.8   pass:err     pass:err
```

Predicted before the run at 16.8 failures per minute, from the measured fact that 81% of
`EmptyCart` calls are followed by a `GetCart` within thirty seconds; measured at 14.8/min at the
strictest layer.

### Its signature is shared by other storage-decoding failures

The registered signature is `("frontend", "Can't access cart storage")` plus a cart-side
`"Protobuf"` event. Those strings identify the failed storage boundary, but not which incompatible
writer or reader produced the bytes.

Nothing separates such causes from the log channel. The ambiguity is recorded here, as `UPD-05`/`UPD-08` and
`UPD-07`/`UPD-10` are: ground truth is the injected change, never the signature, and a collision is
only a problem when nobody wrote it down.

## Provenance

The rate was predicted before the patch was written, by pairing `EmptyCart` and `GetCart` spans from
a healthy control window rather than assuming a session shape. It then passed `git apply --check`, a
real .NET build, an anchor grep in UTF-16, injection into both sites, and a control window that held
zero of the signature.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-16.patch`](UPD-16.patch) to the
pinned source revision named above and building the `cart` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `cart` → `written in an unknown format`.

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
| Qualification basis | **Strict L3 error-event limb.** Passed at 14.8 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Adequate pass with a +4.8/min measured margin. |
| Change realism | The payload stamps stored carts and migrates one real read path; the incomplete second read path is the implementation defect. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
