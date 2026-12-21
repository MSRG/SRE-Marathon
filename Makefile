# SRE-Marathon — Makefile.

PY := python3   # the host preflight stays stdlib-only; everything else runs under uv

.PHONY: help lint status test fmt env score aggregate agent-images app-images app-deploy app-upgrade ob-images ob-deploy ob-upgrade tt-images tt-deploy campaign campaign-dry

help:
	@echo "SRE-Marathon — available targets:"
	@echo "  make lint        ruff check + ruff format --check (third_party excluded)"
	@echo "  make test        offline smoke (no cluster): uv run pytest"
	@echo "  make fmt         ruff format + lint --fix (third_party excluded)"
	@echo "  make score       score a run bundle: make score BUNDLE=<dir> RELEASE=<dir> OUT=<file>"
	@echo "  make aggregate   aggregate scored runs: make aggregate METRICS=<glob> [INDEX=<yaml>] [OUT_DIR=<dir>]"
	@echo "  make agent-images build the container images baseline agents run in"
	@echo "  make app-images  build core-app images from the astronomy-shop fork + load into kind"
	@echo "  make app-deploy  deploy the core app against the pinned fork images"
	@echo "  make app-upgrade after patching the fork: rebuild, load only what changed, redeploy"
	@echo "  make ob-images   build Online Boutique images from the services monorepo + load into kind"
	@echo "  make ob-deploy   deploy Online Boutique (single site) against the pinned images"
	@echo "  make ob-upgrade  rebuild, load only what changed, redeploy Online Boutique"
	@echo "  make tt-images   pull + pin Train Ticket's upstream images, load into the z-b workers (ARGS=--pull-only)"
	@echo "  make tt-deploy   deploy Train Ticket (single site) in waves against the pin (ARGS=\"--only NAME\")"
	@echo "  make campaign    run faults/change_induced/astronomy_shop one at a time (INTERVAL=60 by default)"
	@echo "  make campaign-dry  report which patches apply to the source ref; build nothing"
	@echo "  make status      scorer modules and releases"
	@echo "  make env         host preflight: scripts/env/check.py"
	@echo "  scripts/env/up.sh     full bring-up; quiet.sh / noisy.sh toggle probe+load mode"
	@echo "  scripts/env/evacuate.sh <site> / restore-zone.sh <site>  owner-zone loss drill"

lint:
	uv run ruff check . && uv run ruff format --check .

test:
	uv run pytest

fmt:
	uv run ruff format . && uv run ruff check --fix .

BUNDLE ?=
RELEASE ?=
OUT ?= metrics.json

score:
	@test -n "$(BUNDLE)" || { echo "usage: make score BUNDLE=<dir> [RELEASE=<dir>] [OUT=<file>]"; exit 2; }
	uv run python -m scoring $(BUNDLE) --out $(OUT) $(if $(RELEASE),--release $(RELEASE),)

METRICS ?=
INDEX ?=
OUT_DIR ?= results

aggregate:
	@test -n "$(METRICS)" || { echo "usage: make aggregate METRICS=<glob> [INDEX=<yaml>] [OUT_DIR=<dir>]"; exit 2; }
	uv run python -m analysis $(METRICS) --out $(OUT_DIR) $(if $(INDEX),--index $(INDEX),)

agent-images:
	uv run python scripts/agent_images.py

status:
	@echo "Scorer modules: $$(find scoring -name '*.py' 2>/dev/null | wc -l | tr -d ' ')"
	@echo "Releases: $$(find releases -name release.json 2>/dev/null | wc -l | tr -d ' ')"

env:
	$(PY) scripts/env/check.py

# Core app: images come from the astronomy-shop fork, never the chart's published images
# (envs/apps/astronomy-shop/CHART_PIN.md). app-upgrade is the patch loop — the build is cache-fast and only
# images whose content actually changed are pushed to the kind nodes.
app-images:
	uv run python envs/apps/astronomy-shop/build_images.py $(ARGS)

app-deploy:
	uv run python envs/apps/astronomy-shop/deploy.py

app-upgrade: app-images app-deploy

# Online Boutique: images come from the SRE-Marathon-services monorepo (envs/apps/online-boutique/
# CHART_PIN.md), on the same build → load → pin → deploy loop as the core app.
ob-images:
	uv run python envs/apps/online-boutique/build_images.py $(ARGS)

ob-deploy:
	uv run python envs/apps/online-boutique/deploy.py

ob-upgrade: ob-images ob-deploy

# Train Ticket: upstream's images by tag with digests recorded (envs/apps/train-ticket/UPSTREAM_PIN.md);
# pin → load → staged deploy. tt-deploy takes ARGS, e.g. ARGS="--only ts-station-service".
tt-images:
	uv run python envs/apps/train-ticket/pin_images.py $(ARGS)

tt-deploy:
	uv run python envs/apps/train-ticket/deploy.py $(ARGS)

# Patch campaign: walk faults/change_induced/astronomy_shop through the cluster one at a time, holding
# INTERVAL seconds after every pod is Ready. See faults/patch_campaign/README.md.
INTERVAL ?= 60

campaign:
	uv run python -m faults.patch_campaign run --interval $(INTERVAL) $(ARGS)

campaign-dry:
	uv run python -m faults.patch_campaign run --dry-run
