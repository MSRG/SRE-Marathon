# Astronomy Shop image upgrade

One fork commit is one image tag. `image-pin.json` names that commit.

```bash
export MIRAGE_FORK_REPO=~/astronomy-shop
# commit the fork, then from this repository:
make app-upgrade
```

`make app-upgrade` runs `build_images.py` then `deploy.py`.

- A dirty fork tree is refused. `--allow-dirty` tags `<sha>-dirty` and records `source_dirty: true`.
- `deploy.py` fails if `image-pin.json` is missing.
- Every build recopies `flagd/demo.flagd.json` from the fork.

```bash
make app-images ARGS=--allow-dirty   # tag becomes <sha>-dirty
make app-images ARGS=--skip-build    # images already built: load, sync the flagd corpus, re-pin
make app-images ARGS=--load-only     # reload pinned images into kind
make app-images ARGS=--load-all      # load all 19, ignoring the changed-image check
```

`--load-only` is what a recreated kind cluster needs: `kind delete` drops loaded images.
`scripts/env/up.sh` runs it when a pin is present.

The chart version is `version` in `mirage-astronomy-shop.json`.
