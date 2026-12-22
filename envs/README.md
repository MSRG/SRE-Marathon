# Benchmark environment

This directory defines the cluster, applications, and telemetry stack. Run `scripts/env/up.sh [as|ob|tt]` to deploy a specific application. With no arguments, the script deploys all applications with pinned images. Use `MARATHON_ALERT_INFRASTRUCTURE=1` and `MARATHON_ALERT_APPLICATION=1` to enable infrastructure and application alerts.

| Directory | Purpose |
|---|---|
| `clusters/` | Local two-zone `kind/` cluster, `kubeadm/<name>/` profiles, and `cluster-template.yaml`. See `clusters/README.md`. |
| `apps/astronomy-shop/` | Astronomy Shop (OpenTelemetry Demo fork) image builds, Helm deployment, site inventory, flagd corpus, probe overlays, and failback. |
| `apps/online-boutique/` | Online Boutique image builds, Helm deployment, namespace inventory, and alert rules. |
| `apps/train-ticket/` | Train Ticket manifest generation, image pinning, staged deployment, alert rules, and Locust workload. |
| `apps/second-app-nodeports.yaml` | NodePort services for Online Boutique and Train Ticket on non-kind clusters. |
| `telemetry/` | Prometheus, alert rules, blackbox exporter, collector, log agent, Loki, and Jaeger. `deploy.py` installs the stack and `measure.py` queries it. |
| `chaos/` | Pinned Chaos Mesh chart for fault injection. Zone topology is configured separately. |

The applications operate independently. `telemetry/deploy.py` collects namespaces from `apps/astronomy-shop/sites.json` and each other application’s `apps/<app>/namespaces.json`. It configures the collector filter, log agent, and kube-state-metrics with the combined list, then merges each `values-prometheus-alerts.yaml` into the base rules.

For Astronomy Shop, `site_profile.py` generates deployments from the owner zone, disaster recovery zone, namespaces, and listener port in `apps/astronomy-shop/sites.json`. `failback.py` returns a site to its owner zone.

`build_images.py` builds the fork in `third_party/SRE-Marathon-services/astronomy-shop/` and writes `image-pin.json`. `apps/online-boutique/build_images.py` builds Online Boutique images. `apps/train-ticket/pin_images.py` pulls Train Ticket images and pins their digests. All three use `harness/source_tree.py`. Set `MIRAGE_FORK_REPO` or `MIRAGE_SERVICES_REPO` to use a local checkout.

The harness records rules from `telemetry/values-prometheus.yaml`, the two optional layers, and each application’s `values-prometheus-alerts.yaml`. Each `release.json` identifies its rule pack from `telemetry/alert-rule-catalog.yaml`.

The memory limits in `apps/astronomy-shop/values-two-zone.yaml` affect evaluation. Insufficient memory can cause repeated restarts and sustained errors.
