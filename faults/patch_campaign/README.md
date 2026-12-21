# Patch-campaign spike

Runs the `faults/change_induced/astronomy_shop/` corpus through the cluster **one patch at a time**, holding a
configurable interval after every pod is Ready before moving to the next. It began as an
exploration of the inject/revert loop and is now load-bearing: `faults/catalog.py` and
`faults/patch_actuator.py` import it to build and roll the Director's `patch.UPD-*` rows, and
`harness/rollout.py` lifted its publish, roll, and wait steps for the harness's fix-forward tool. It
lives under `faults/` beside the actuator that calls it; the campaign CLI below is the operator's
way of walking the patch corpus one card at a time.

```bash
python -m faults.patch_campaign run                    # all patches, 60s hold after Ready
python -m faults.patch_campaign run --interval 300     # 5-minute hold
python -m faults.patch_campaign run --only UPD-06,UPD-09
python -m faults.patch_campaign run --skip UPD-01      # everything but the named ids
python -m faults.patch_campaign run --dry-run          # which patches apply; build nothing
python -m faults.patch_campaign revert                 # everything back to baseline
```

## One step

1. Reset a detached worktree of `--source-ref` (default: the image pin's `source_commit`) — never
   the operator's checkout.
2. `git apply` the patch; a patch that does not apply is **skipped, not fatal**, and reported.
3. Build each service the patch touches, then **assert an anchor string is inside the image**.
4. `kind load` onto every worker, then `kubectl set image` on each Deployment (plus any env the
   patch introduces). Current Pod placement is not a scheduling constraint, so loading only its
   present zone can leave the rolling replacement in `ImagePullBackOff`.
5. Wait until Ready pods for those services are on the new image (replica-count Ready is not enough).
6. Hold `--interval` seconds, **measured from Ready** — a slow rollout does not eat the hold.
7. Revert to baseline, unless `--accumulate`.

Patch image tags include the first 12 hexadecimal characters of both the resolved source commit
and the patch SHA-256. An unqualified historical `upd-XX-service` image is therefore never reused
as current-pin evidence merely because it contains the same anchor.

Every live `run` writes its own journal, `runs/director/patch-campaign-<utc>.jsonl`, in the
Director's row schema (`kind: "injection"`, `fault_key: "patch.<ID>"`); `--dry-run` and
`--build-only` write none. When the Director drives a schedule, its own inject/revert rows land in
`runs/director/<schedule>.jsonl` as well.

## Why `--interval` is measured from Ready, not from the rollout call

A rollout can take 30 s or 4 minutes depending on image pull and probe timing. Measuring the hold
from the rollout call means the actual steady-state exposure varies by that much between patches,
which quietly makes windows incomparable. Measuring from Ready gives every patch the same
steady-state soak.

Sixty seconds is the default because it is enough for the stock load generator to drive the
changed path. It is **not** enough to reproduce the problems corpus's own measurements, which used
a 5-minute window — use `--interval 300` for that.

## Two deliberate departures from `faults/change_induced/tools/build_update_image.sh`

**Builds use the layer cache.** That script forces `--no-cache` because a cached build once
silently dropped a patch, leaving "the fault is unobservable" and "the patch never landed"
indistinguishable in the data. The fix that actually catches this is the anchor assertion, which is
kept here in full — export and scan the image filesystem in both UTF-8 and UTF-16LE (the .NET
NativeAOT cart binary uses the latter), because these runtime images are distroless and
`docker run sh` fails identically whether or not the patch landed. `--no-cache`
across every service of every patch turns a campaign into hours; pass `--no-cache` for the strict
path.

**Injection rolls the Deployment**, rather than adding a bare Pod beside it. The Deployment form
makes the fault a real revision, so `kubectl rollout undo` and image-digest durability checks behave
as they do for any deploy. The bare-Pod form the corpus was measured with leaves the healthy replica
serving and is the better shape for slice-scoped exposure — it is **not** implemented here, so a
problem card that needs partial exposure must say so rather than assume this runner provides it.

## Applicability

The combined content stack contains 200 current identities, `UPD-01` through `UPD-200`. Services
and runtime categories are read from their problem documents, while anchors remain explicit
build-verification data. Three serial live Director runs admitted `UPD-01..59`, `UPD-60..100`, and
`UPD-101..200` in turn (`faults/README.md` records each). `--source-ref` defaults to the image pin's
`source_commit`; always run `--dry-run` at that ref before building, because applicability belongs
to that exact pin and not to a historical label or the older branch-name default `campaign.py`
still carries. A Director injection resolves the source commit from the image pin automatically.

## Build `frontend` with `--no-cache`

A cached `frontend` build produced an image with the patch missing — `UPD-01`'s
`PriceIntegrityError` anchor was absent — and the assertion refused it. Use
`--build-only --no-cache` when establishing a strict current-pin build. Cold first builds are slow
because base images and npm content are being fetched, which is easy to mistake for the build
itself being slow.

## Disk is the real constraint, and it bites Kafka first

Patch images plus their build cache can fill the Docker VM, and the first thing to
fail was not the campaign: Strimzi's brokers in both state domains took `KafkaStorageException:
log dir is already offline` and crash-looped. Patch images are cheap to rebuild and worth deleting
after a campaign; `docker builder prune -af` plus `crictl rmi --prune` on the nodes recovers the
room, after which deleting the Kafka pods brings them back. Watch `df` on the nodes, not just the
host.

## Catalog

Services come from each problem document's own `**Service:**` metadata header, so this spike cannot
drift from `faults/change_induced/` the way a copied table would; it parses both spellings the corpus uses
(`frontend + checkout` and `quote (+ frontend)`). Runtime category is derived from the document's
SoCC subtype. Only two things are stated here that the documents do not carry: the build anchors,
which are build-verification data, and current `UPD-09`'s
`RECOMMENDATION_ROTATION_SLOTS=8`, which the corpus documents as part of its defect rather than as a
workaround.

## Limitations

No scheduler and no benign-change decoys: patches land when the runner reaches them, so onset times
and change density remain the storm schedule's problem (`python -m harness.schedule`), and the feed
is currently all signal. The
baseline is whatever `envs/apps/astronomy-shop/image-pin.json` names, so re-pinning mid-campaign makes `revert`
target the wrong images. Re-running `envs/apps/astronomy-shop/deploy.py` resets every service and silently
withdraws an in-flight campaign.
