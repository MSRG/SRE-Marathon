# `envs/`

The cluster the benchmark runs against: the kind topology, the three applications, and the
telemetry stack. Bring-up is `scripts/env/up.sh [as|ob|tt]`. With no argument it loads and
deploys every application that has an image pin.
`MARATHON_ALERT_INFRASTRUCTURE=1` and `MARATHON_ALERT_APPLICATION=1` turn on the two opt-in alert layers.

| Directory | What it owns |
|---|---|
| `clusters/` | The clusters: `kind/` (the local two-zone default), `kubeadm/<name>/` profiles for clusters of real machines, and `cluster-template.yaml`. See `clusters/README.md`. |
| `apps/astronomy-shop/` | Astronomy Shop (OpenTelemetry Demo fork): image build, Helm deploy, site inventory, flagd corpus, probe overlays, failback. |
| `apps/online-boutique/` | Online Boutique: image build, Helm deploy, namespace inventory, alert pack. |
| `apps/train-ticket/` | Train Ticket: manifest renderer, image pin, staged deploy, alert pack, Locust workload. |
| `apps/second-app-nodeports.yaml` | NodePort Services for Online Boutique and Train Ticket on a cluster that is not kind. |
| `telemetry/` | Prometheus, alert rules, blackbox exporter, collector, log agent, Loki, Jaeger. `deploy.py` installs it; `measure.py` reads it. |
| `chaos/` | Chaos Mesh chart pin. Chaos is for injected faults, not for the zone topology. |

The three applications do not call each other. Telemetry discovers them: Astronomy Shop namespaces
come from `apps/astronomy-shop/sites.json`, and each other application lists its namespaces in
`apps/<app>/namespaces.json`. `telemetry/deploy.py` unions those into the collector filter, the
log agent, and kube-state-metrics, and merges each `values-prometheus-alerts.yaml` after the base pack.

`apps/astronomy-shop/sites.json` is the site inventory (owner zone, DR zone, namespaces, listener
port). `site_profile.py` renders the deployment from it. `build_images.py` builds the fork under
`third_party/SRE-Marathon-services/astronomy-shop/` and writes `image-pin.json`. `failback.py`
returns a site to its owner zone. Online Boutique images are built by
`apps/online-boutique/build_images.py`. Train Ticket images are pulled and digest-pinned by
`apps/train-ticket/pin_images.py`. All three read their source through `harness/source_tree.py`
(`MIRAGE_FORK_REPO` / `MIRAGE_SERVICES_REPO` select a checkout instead of the export).

Alert rules deployed from `telemetry/values-prometheus.yaml`, the two opt-in layers, and each
application's `values-prometheus-alerts.yaml` are what the harness records. Each release's
`release.json` names its pack. `telemetry/alert-rule-catalog.yaml` is the catalog those packs are
drawn from. The memory limits in `apps/astronomy-shop/values-two-zone.yaml` are part of the scored
configuration: a limit below what the process uses crash-loops and holds the error rate up.
