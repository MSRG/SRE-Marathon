# Cluster configuration

All clusters use the same episode configurations and schedules from `harness/configs/eval/`. Provisioning and endpoint addresses vary by cluster.

```
envs/clusters/
├── kind/                       the local two-zone kind cluster (the default)
│   ├── cluster.yaml            kind config: 1 control plane, 4 workers (z-a ×2, z-b ×2)
│   ├── topology.py             the inter-zone latency plan scripts/env/interzone_latency.sh applies
│   ├── coredns-neutral-patch.yaml
│   └── README.md
├── kubeadm/                    clusters of real machines, one directory each
│   └── sremarathon/
│       ├── profile.yaml        what run-storm.sh --cluster sremarathon applies
│       └── telemetry-nodeports.yaml
└── cluster-template.yaml       the profile to copy for a new kubeadm cluster
```

## kind

The default kind deployment requires no profile. `scripts/env/up.sh` creates the cluster from `kind/cluster.yaml`. The harness accesses Prometheus, Loki, Jaeger, and the frontend at `127.0.0.1` through `scripts/env/port-forward.sh` and `extraPortMappings` in `kind/cluster.yaml`. See [`kind/README.md`](kind/README.md).

```bash
bash harness/schedules/run-storm.sh harness/configs/eval/storm-astro-seed8.yaml
```

## kubeadm

Provision the cluster in advance and configure its kubectl context on the harness host. The `--recreate-cluster` option is unavailable for kubeadm.

`run-storm.sh --cluster <name>` uses `harness/cluster_profile.py` to apply `kubeadm/<name>/profile.yaml` to a temporary copy of the episode configuration. The profile changes three settings.

- It sets NodePort URLs for the three telemetry services and the frontend for the selected `namespace`.
- It appends `-<name>` to run and release IDs to isolate each cluster’s `refs.json` in `releases/<release>-<name>/`.
- It specifies the required kubectl context and image registry (`MIRAGE_REGISTRY`).

The runner applies the profile’s `manifests:` before each readiness check. The schedule, including `problems:`, ticks, scoring expressions, and agent, remains unchanged.

```bash
bash harness/schedules/run-storm.sh harness/configs/eval/storm-astro-seed8.yaml --check --cluster sremarathon
bash harness/schedules/run-storm.sh harness/configs/eval/storm-astro-seed8.yaml --cluster sremarathon
```

### Adding a cluster

```bash
mkdir envs/clusters/kubeadm/<name>
cp envs/clusters/cluster-template.yaml envs/clusters/kubeadm/<name>/profile.yaml
cp envs/clusters/kubeadm/sremarathon/telemetry-nodeports.yaml envs/clusters/kubeadm/<name>/
```

Replace every `<placeholder>` in `profile.yaml`. The template header describes the required values and initial setup, including available NodePorts, registry-specific image pins, and NodePorts for Online Boutique and Train Ticket. The runner rejects profiles with unresolved placeholders.
