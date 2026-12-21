# UPD-25 — cart: version-4 validation arrives before the caller migration

> **SoCC'22 main type:** code · **subtype:** Datatype, validation, exception handling
> **Service:** `cart` · **Carrier:** image
> **Origin:** authored through `problems/tools/autopatch`, forged and harvested by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-42`. Renumbering changes the current candidate id only.

## What this update ships

This authored validation scenario models a move from time-and-node-derived version 1 UUID cart keys
to random version 4 UUIDs. The payload adds the reader-side requirement before the stock caller has
changed the UUID version it emits; it is not a claim about an upstream product roadmap.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-25.patch` (1 file, +11).

## Where the defect sits

**The modeled reader contract changed on a mixed-client path.**

```csharp
private static bool IsRandomUuid(string value) =>
    Guid.TryParse(value, out _) && value.Length == 36 && value[14] == '4';
…
if (!IsRandomUuid(request.UserId))
{
    throw new RpcException(new Status(StatusCode.InvalidArgument,
        "cart rejected: a cart id must be a random (version 4) UUID"));
}
```

Character 14 of a UUID is its version, and the check is correct: it reads the version and refuses
anything that is not 4. The stock synthetic client mints every cart with a version 1 id —

```python
user = str(uuid.uuid1())        # locustfile.py, in add_to_cart
```

— so every measured add is refused. The browser path is already different:

```ts
userId: v4()                       // Session.gateway.ts
body: { item, userId }             // Api.gateway.ts, addCartItem
```

The source therefore contains a conforming UUIDv4 cart producer and an older UUIDv1 stock producer.
The defect is removing compatibility at the reader before that second producer migrates.

**The same check does not fail the browser producer.** The historical treatment is loud because its
stock traffic uses the older direct-cart path, not because every repository caller uses UUIDv1.

## What it produced

| | control | injected |
|---|---:|---:|
| `cart rejected: a cart id must be a random (version 4) UUID` (cart) | **0** | **86** |
| `INVALID_ARGUMENT: cart rejected` (frontend) | **0** | **86** |
| cart error lines in the window | 0 | **172** |
| `shipping quote failure` (frontend, second order) | 0 | **29** |

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-25          0.0    63.2    63.2    40.2    40.2   pass:err     pass:err
```

L0 halves at L2 in the usual C# way — the template and its rendering folded onto one event.

**The second-order failure is the interesting half.** Refusing the add leaves the cart empty, so
checkout goes on to ask for a shipping quote on nothing, and that fails too. The symptom therefore
appears on a service the fault never touched, wearing a message about the *email* service because
the checkout caller mislabels that downstream failure. A reader who starts from the loudest
unfamiliar error starts two hops from the cause.

## Provenance

Both halves of the measured predicate were read out of the load generator before the patch was
written: `add_to_cart` mints with `uuid1` and `on_start` mints sessions with `uuid4`. The second
source pass also confirmed that the browser `SessionGateway` uses UUIDv4 and its `ApiGateway` uses
that value as the cart key. The rate was estimated at about 19 refusals a minute and the run
produced 17.2.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-25.patch`](UPD-25.patch) to the
pinned source revision named above and building the `cart` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `cart` → `cart rejected: a cart id must be a random`.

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
| Change realism | The browser gateway already produces UUIDv4 cart keys, while the historical stock client produces UUIDv1 keys; the payload removes compatibility before that older producer migrates. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 40.2 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Strong signal margin of +30.2/min in this window. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
