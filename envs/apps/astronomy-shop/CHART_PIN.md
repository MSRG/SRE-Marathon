# Astronomy Shop chart + image pin

Images are built from `third_party/SRE-Marathon-services/astronomy-shop/` (`SOURCE_COMMIT`, or a
checkout named by `MIRAGE_FORK_REPO`). `build_images.py` writes `image-pin.json` and copies the
fork's flagd corpus into `flagd/`. `deploy.py` writes that corpus into the chart ConfigMap
`flagd-config` after Helm. `flagd`, `postgresql`, and `valkey-cart` keep the chart's upstream images.

## Chart

- Repository: `https://open-telemetry.github.io/opentelemetry-helm-charts`
- Chart: `open-telemetry/opentelemetry-demo`
- Chart version: `0.40.10`
- Chart appVersion: `2.2.0` (chart metadata, not the image tag)
- Chart archive SHA-256: `56031427872101cbfce7974156de28c3b3223083d69abc7c4ead6902bc568717`

## Images

Tag `mirage/demo:<fork-short-sha>-<component>` for the 19 components that use `default.image`.
Repository and tag are passed from `image-pin.json` (`--set-string`).

## Deploy

Bundled Prometheus, Grafana, Jaeger, OpenSearch, and the demo Collector are disabled.
`envs/telemetry/` provides the namespace-local `otel-collector` alias. `deploy.py` adds the probes
in `overlays/` after Helm. The `flagd-ui` sidecar is disabled.

```bash
uv run python envs/apps/astronomy-shop/build_images.py
uv run python envs/apps/astronomy-shop/deploy.py
```
