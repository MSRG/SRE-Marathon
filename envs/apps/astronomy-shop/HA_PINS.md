# Stateful HA pins

Verified 2026-09-03 from upstream release artifacts and multi-architecture image manifests.

| Component | Artifact | Version | SHA-256 / image index digest |
| --- | --- | ---: | --- |
| CloudNativePG operator | `cnpg/cloudnative-pg` | chart `0.29.0`, app `1.30.0` | `668e065ff53508d58238788fd35b355a925060843629a951df0e6a9362e6d32f` |
| CloudNativePG operator image | `ghcr.io/cloudnative-pg/cloudnative-pg` | `1.30.0` | `sha256:a2701eb97cdd2a34b1fdb2cb51987f544b706e40bec72ae7146cd8580efefebb` |
| PostgreSQL | `ghcr.io/cloudnative-pg/postgresql` | `17.6` | `sha256:30b304a2e300ed80b6d1b740e4369e9b0f25599fb518de78c01fd9f25531791b` |
| Strimzi operator | `strimzi/strimzi-kafka-operator` | chart/app `1.1.0` | `d80c9500049594926d2258345ffd04556abef0cbef9aa3f9ae8be25d96635c74` |
| Strimzi operator image | `quay.io/strimzi/operator` | `1.1.0` | `sha256:0b18356206d5b98888bb1bca6acd389bbb302ecdcb5f7ea697ddfefbe1a653e6` |
| Kafka | `quay.io/strimzi/kafka` | `1.1.0-kafka-4.3.0` | `sha256:b6848a53c01eec98b37866450a1227c3a41707785ec65b37063d2733a105bf36` |
| Valkey | `valkey/valkey` | `9.0.1-alpine3.23` | `sha256:c106a0c03bcb23cbdf9febe693114cb7800646b11ca8b303aee7409de005faa8` |
| Valkey exporter | `ghcr.io/oliver006/redis_exporter` | `v1.89.0-alpine` | `sha256:d4e0a0ad55fa4f968eea4519b518b16dac887debd06c790a6be2f60940538d82` |
| Valkey client gateway | `haproxy` | `3.2.4-alpine3.22` | `sha256:436a5691e6fd563ca4090e351048fda1066bec93b595cc8eaf26988c65eb1152` |
| Site failover controller | `python` | `3.12.11-alpine3.22` | `sha256:efcdfa6a6b2fd2afb9c7dfa9a5b288a6f68338b5cfdebe6b637d986067d85757` |
| PostgreSQL failback job | `registry.k8s.io/kubectl` | `v1.36.1` | `sha256:d08f476d04d0e30f426f06bc6ff6c38913aaa4591943046b77e2f74a72d3611c` |

Chart repositories:

- `https://cloudnative-pg.github.io/charts`
- `https://strimzi.io/charts/`

The chart-native PostgreSQL, Valkey, and Kafka Deployments are disabled. Each site has its own
CNPG cluster, Valkey, and Kafka, rendered from `sites.json`. Fail a site over with
`scripts/env/evacuate.sh <site>` and return it with `scripts/env/restore-zone.sh <site>`.
