# Online Boutique chart + image pin

The chart and the images come from `third_party/SRE-Marathon-services/` (`SOURCE_COMMIT`, or a
checkout named by `MIRAGE_SERVICES_REPO`). The chart is `online-boutique/helm-chart` at that
commit. `build_images.py` writes `image-pin.json`. `redis-cart` keeps the chart's upstream image.

## Pin

- Monorepo commit: `ef3aa8d7` (`image-pin.json` has the full SHA)
- Chart: `online-boutique/helm-chart`, version `0.10.6-marathon.1`
- Images: `mirage/online-boutique/<service>:<monorepo-short-sha>`

## Deploy

The default site is `z-a` (`online-boutique-a`); `--site z-b` selects `online-boutique-b`, and
`--site both` deploys both. `values-kind.yaml` disables the LoadBalancer Service,
points telemetry at the `otel-collector` alias, and keeps the chart's Locust workload.

```bash
uv run python envs/apps/online-boutique/build_images.py --build-only
uv run python envs/apps/online-boutique/build_images.py --load-only
uv run python envs/apps/online-boutique/deploy.py
```
