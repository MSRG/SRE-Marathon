# Astronomy Shop patch campaigns

The campaign runner applies patches from `faults/change_induced/astronomy_shop/` sequentially. Each observation interval starts once all affected pods are ready. `faults/catalog.py` and `faults/patch_actuator.py` use this implementation for `patch.UPD-*` injections. The fix-forward tool in `harness/rollout.py` follows the same image publication, rollout, and readiness procedure.

```bash
python -m faults.patch_campaign run                    # all patches, 60s hold after Ready
python -m faults.patch_campaign run --interval 300     # 5-minute hold
python -m faults.patch_campaign run --only UPD-06,UPD-09
python -m faults.patch_campaign run --skip UPD-01      # everything but the named ids
python -m faults.patch_campaign run --dry-run          # which patches apply; build nothing
python -m faults.patch_campaign revert                 # everything back to baseline
```

## Patch lifecycle

1. Reset a detached worktree at `--source-ref`, which defaults to the image pin’s `source_commit`. The operator’s checkout remains unchanged.
2. Apply the patch with `git apply`. Report and skip patches that fail to apply.
3. Build each affected service and verify that its image contains the expected anchor string.
4. Run `kind load` on every worker, then update each Deployment with `kubectl set image` and any new environment variables. Replacement pods can move between zones, so loading only the current zone risks `ImagePullBackOff`.
5. Verify that ready pods for each affected service use the new image. Replica counts alone cannot confirm this.
6. Maintain the fault for `--interval` seconds after readiness.
7. Restore the baseline unless `--accumulate` is set.

Image tags include the first 12 hexadecimal characters of both the resolved source commit and the patch SHA-256 digest. An older `upd-XX-service` image with a matching anchor cannot establish that the current revision was built.

Each live `run` writes `runs/director/patch-campaign-<utc>.jsonl` using the Director’s schema (`kind: "injection"`, `fault_key: "patch.<ID>"`). `--dry-run` and `--build-only` omit the journal. For scheduled injections, the Director also records injection and recovery in `runs/director/<schedule>.jsonl`.

## Observation interval

Image pulls and readiness probes can extend rollout times from 30 seconds to four minutes. Starting the interval at readiness gives every patch the same exposure time.

The default 60 seconds allows the standard load generator to exercise the modified path. Use `--interval 300` to reproduce the original five-minute measurements.

## Differences from `faults/change_induced/tools/build_update_image.sh`

The campaign enables Docker layer caching to reduce build time. The helper script uses `--no-cache` because a cached build previously omitted a patch. The campaign verifies the patch by scanning the exported image filesystem for the anchor in UTF-8 and UTF-16LE, the encoding used by the .NET NativeAOT cart binary. Distroless images lack the shell required for `docker run sh`. Use `--no-cache` to force a clean build.

Each injection creates a Deployment revision, supporting `kubectl rollout undo` and image digest checks. The original measurements used a separate pod alongside the healthy replica for partial exposure. This runner cannot reproduce partial exposure, so document that requirement on the problem card.

## Applicability

The 200 patches span `UPD-01` through `UPD-200`. The runner reads services and categories from the problem documents and uses explicit anchors to verify builds. Three sequential live Director runs admitted `UPD-01..59`, `UPD-60..100`, and `UPD-101..200` (see `faults/README.md`).

Run `--dry-run` against the exact `--source-ref` before building. Historical labels and the older branch default in `campaign.py` cannot establish patch compatibility. The Director resolves the source commit automatically from the image pin.

## Build `frontend` with `--no-cache`

The anchor check rejected a cached `frontend` image missing the `PriceIntegrityError` marker for `UPD-01`. Use `--build-only --no-cache` to verify a clean build at the pinned revision. Initial builds also download base images and npm dependencies.

## Disk usage and Kafka recovery

Monitor `df` on the nodes and host. Patch images and build caches can exhaust the Docker VM’s disk space. In a previous campaign, Strimzi brokers in both state domains repeatedly failed with `KafkaStorageException: log dir is already offline`.

After a campaign, remove unneeded patch images. `docker builder prune -af` clears unused build cache and `crictl rmi --prune` removes unused node images. Once space is available, delete the affected Kafka pods so Kubernetes can recreate them.

## Catalog

The runner reads the `**Service:**` header in each problem document, including both `frontend + checkout` and `quote (+ frontend)` formats. It derives the runtime category from the SoCC subtype. Build anchors and `RECOMMENDATION_ROTATION_SLOTS=8` for `UPD-09` are specified separately. The problem document describes that setting as part of the defect.

## Limitations

The runner applies patches sequentially without benign changes. Use `python -m harness.schedule` to control onset times and change density. Keep `envs/apps/astronomy-shop/image-pin.json` fixed throughout the campaign because `revert` uses it to select baseline images. Running `envs/apps/astronomy-shop/deploy.py` resets all services and cancels active changes.
