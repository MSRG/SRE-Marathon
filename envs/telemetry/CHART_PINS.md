# Agent telemetry chart pins

Verified 2026-09-03 from the official Helm repositories:

| Release | Repository/chart | Chart | Application | Archive SHA-256 |
| --- | --- | ---: | ---: | --- |
| `agent-prometheus` | `prometheus-community/prometheus` | `29.19.0` | `v3.13.1` | `4759df130d0a25a1f9a95e06df03bc0f69ca2c56a6c81bc779ac765e1def1e58` |
| `dns-prober` | `prometheus-community/prometheus-blackbox-exporter` | `11.18.0` | `v0.28.0` | `19322b26614c62d6277a1471e26c0b5379ce9ebf43897e01ab85d3e164594ab8` |
| `loki` | `grafana/loki` | `7.1.0` | `3.6.8` | `34361cca2bbb6fa975fd1aeec4f9d5e2b91e2c99af7dd6f9c14ef7fe646493d1` |
| `jaeger` | `jaegertracing/jaeger` | `3.4.1` | `1.53.0` | `21129f23b3b72413fd3cecef463a7a37a3d659ff1034d2729c3862d8118c7c2d` |
| `otel-agent`, `otel-agent-logs` | `open-telemetry/opentelemetry-collector` | `0.165.0` | `0.156.0` | `b592ea064d9b906930cac2d22b88eeb1bc82f12d5ed07fd20792de2c051ca3c5` |

Repositories:

- `https://prometheus-community.github.io/helm-charts`
- `https://grafana.github.io/helm-charts`
- `https://jaegertracing.github.io/helm-charts`
- `https://open-telemetry.github.io/opentelemetry-helm-charts`

The stack runs in `observe-agent`. Prometheus, Alertmanager, Loki, and Jaeger use the kind
`standard` storage class and 24-hour retention where the backend supports it. Jaeger chart 3.4.1
stores traces in single-process Badger.

The Collector's `span_metrics` connector writes the RPC RED metrics, caps aggregation at 5,000
series, and drops `userId`, `orderId`, `productId`, and `traceId` labels before Prometheus export.

Only the central Collector accepts application OTLP. Its RBAC, processors, and exporters cover the
namespaces from `envs/apps/astronomy-shop/sites.json` plus each other application's `namespaces.json`.
Images: `otel/opentelemetry-collector-contrib:0.156.0` for the central Collector, and
`otel/opentelemetry-collector-k8s:0.156.0` for the log DaemonSet, which reads only those pod log
paths. `MARATHON_ALERT_INFRASTRUCTURE=1` adds cluster scrape jobs, the `dns-prober`, and probes of
the four active/DR frontend Services through CoreDNS.

Node exporter is enabled only as the TCP 9100 occupant for the service-port-conflict fault. It is
not a Prometheus scrape target.
