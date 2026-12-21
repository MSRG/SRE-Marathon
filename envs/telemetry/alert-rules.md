# Alert rules

`deploy.py` merges, in order: the pack (`values-prometheus.yaml`), each application's pack
(`envs/apps/<app>/values-prometheus-alerts.yaml`), then each enabled layer. A layer's scrape jobs
are added by name and may not redefine a job the pack already has.

```bash
uv run python envs/telemetry/deploy.py
MARATHON_ALERT_INFRASTRUCTURE=1 uv run python envs/telemetry/deploy.py
MARATHON_ALERT_INFRASTRUCTURE=1 MARATHON_ALERT_APPLICATION=1 uv run python envs/telemetry/deploy.py
```

`scripts/run_e2e.py` turns both layers on by default. `--alert-layers none` turns both off.
`harness/schedules/run-storm.sh` passes `all` for an Astronomy Shop episode and `none` for the
other applications, because both layers read sources only the Astronomy Shop has.

Do not pass an application's pack as a separate Helm `--values` file. Helm would replace the pack's
rule groups. `deploy.py` merges them in Python.

- Desired-replica rules require a positive desired count, so scaled-down DR workloads stay quiet.
- User, order, product, and trace ids are not metric labels. The Application preflight refuses a deploy where one appears.
- RPC rules require at least 0.02 calls per second per series.
- `alert-rule-catalog.yaml` is the machine-readable inventory. A unit test holds it equal to the values files.
- `StatefulSetNotReady` and `PersistentVolumeClaimPending` are in the catalog and not deployed. kube-state-metrics does not watch the state namespaces.

Online Boutique rules are prefixed `OB` and Train Ticket rules `TT`, so a release's preflight can
tell which pack is loaded. The expressions are in each application's `values-prometheus-alerts.yaml`.

## Pack (18) — `values-prometheus.yaml`

| Rule | Group | Severity | For |
|---|---|---|---|
| `AstronomyShopTelemetryDown` | astronomy-shop.telemetry | critical | 30s |
| `HighRequestErrorRate` | astronomy-shop.goldensignals | critical | 1m |
| `EndpointErrorRate` | astronomy-shop.goldensignals | critical | 1m |
| `HighRequestRate` | astronomy-shop.goldensignals | warning | 1m |
| `HighRequestLatency` | astronomy-shop.goldensignals | critical | 1m |
| `MessageConsumerLag` | astronomy-shop.messaging | warning | 2m |
| `EndpointErrorRateSensitive` | astronomy-shop.coverage | warning | 1m |
| `ServiceLatencyElevated` | astronomy-shop.coverage | warning | 1m |
| `PodStatusError` | astronomy-shop.workload | critical | 1m |
| `FailedPodsDetected` | astronomy-shop.workload | critical | 1m |
| `PendingPodsDetected` | astronomy-shop.workload | warning | 1m |
| `PodSchedulingFailure` | astronomy-shop.workload | warning | 30s |
| `DeploymentNotReady` | astronomy-shop.workload | critical | 1m |
| `PodContainerRestarting` | astronomy-shop.workload | warning | 1m |
| `PodNotReady` | astronomy-shop.workload | warning | 2m |
| `ContainerOOMKilled` | astronomy-shop.catalog | critical | 1m |
| `DeploymentGenerationMismatch` | astronomy-shop.catalog | warning | 5m |
| `DeploymentReplicasUnavailable` | astronomy-shop.catalog | warning | 5m |

## Infrastructure (15) — `MARATHON_ALERT_INFRASTRUCTURE=1`

Needs cAdvisor, CoreDNS, the API server, the DNS prober, and node series from kube-state-metrics.

| Rule | Group | Severity | For |
|---|---|---|---|
| `ContainerCPUThrottlingHigh` | astronomy-shop.infrastructure.containers | warning | 5m |
| `ContainerCPUUsageHigh` | astronomy-shop.infrastructure.containers | warning | 10m |
| `ContainerMemoryNearLimit` | astronomy-shop.infrastructure.containers | critical | 5m |
| `ContainerWorkingSetHigh` | astronomy-shop.infrastructure.containers | warning | 10m |
| `ContainerFileDescriptorUsageHigh` | astronomy-shop.infrastructure.containers | warning | 1m |
| `ContainerNetworkReceiveErrors` | astronomy-shop.infrastructure.containers | warning | 5m |
| `ContainerNetworkTransmitErrors` | astronomy-shop.infrastructure.containers | warning | 5m |
| `ContainerNetworkDrops` | astronomy-shop.infrastructure.containers | warning | 5m |
| `NodeNotReady` | astronomy-shop.infrastructure.cluster | critical | 5m |
| `NodeMemoryPressure` | astronomy-shop.infrastructure.cluster | warning | 5m |
| `NodeDiskPressure` | astronomy-shop.infrastructure.cluster | warning | 5m |
| `NodePIDPressure` | astronomy-shop.infrastructure.cluster | warning | 5m |
| `KubeAPIServerErrorRateHigh` | astronomy-shop.infrastructure.cluster | critical | 5m |
| `CoreDNSServiceResolutionFailed` | astronomy-shop.infrastructure.cluster | critical | 1m |
| `CoreDNSLatencyHigh` | astronomy-shop.infrastructure.cluster | warning | 5m |

## Application (15) — `MARATHON_ALERT_APPLICATION=1`

Needs the span-metrics connector, the checkout and payment counters, and the Kafka and Valkey exporters.

| Rule | Group | Severity | For |
|---|---|---|---|
| `RPCClientErrorRateHigh` | astronomy-shop.application | critical | 5m |
| `RPCClientLatencyHigh` | astronomy-shop.application | warning | 5m |
| `CheckoutSuccessRateLow` | astronomy-shop.application | critical | 5m |
| `PaymentFailureRateHigh` | astronomy-shop.application | critical | 5m |
| `EmptyCartCheckoutDetected` | astronomy-shop.application | critical | 1m |
| `KafkaBrokerDown` | astronomy-shop.kafka | critical | 2m |
| `KafkaConsumerGroupLagHigh` | astronomy-shop.kafka | warning | 5m |
| `KafkaConsumerLagIncreasing` | astronomy-shop.kafka | warning | 10m |
| `KafkaProduceErrorRateHigh` | astronomy-shop.kafka | critical | 5m |
| `KafkaConsumeErrorRateHigh` | astronomy-shop.kafka | critical | 5m |
| `ValkeyDown` | astronomy-shop.valkey | critical | 2m |
| `ValkeyMemoryUsageHigh` | astronomy-shop.valkey | warning | 5m |
| `ValkeyEvictionsHigh` | astronomy-shop.valkey | warning | 5m |
| `ValkeyRejectedConnections` | astronomy-shop.valkey | critical | 1m |
| `ValkeyBlockedClients` | astronomy-shop.valkey | warning | 5m |
