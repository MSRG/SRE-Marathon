# `envs/clusters/`

The clusters the benchmark runs on. The episode configs under `harness/configs/eval/` and their
schedules are the same on every cluster. What differs is how the cluster is built, and where the
harness reads telemetry and the frontend from.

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

No profile. The episode configs are written for kind: they read Prometheus, Loki, Jaeger and the
frontend on `127.0.0.1`, through `scripts/env/port-forward.sh` and the `extraPortMappings` in
`kind/cluster.yaml`. `scripts/env/up.sh` creates the cluster from `kind/cluster.yaml`. See
[`kind/README.md`](kind/README.md).

```bash
bash harness/schedules/run-storm.sh harness/configs/eval/storm-astro-seed8.yaml
```

## kubeadm

Prerequisite: a functional kubeadm cluster, already provisioned. The benchmark does not create or
rebuild it (`--recreate-cluster` is refused); the harness host needs a kubectl context for it.

A profile, `kubeadm/<name>/profile.yaml`, is applied to a temporary copy of the episode config by
`run-storm.sh --cluster <name>` (`harness/cluster_profile.py`). It changes the following:

- the three telemetry URLs, and the frontend, chosen by the config's `namespace`, to the cluster's
  node ports;
- the run and release ids, which gain a `-<name>` suffix, so the cluster's null references live in
  `releases/<release>-<name>/` and never share a `refs.json` with another cluster;
- the kubectl context the run insists on, and the registry the nodes pull from (`MIRAGE_REGISTRY`).

The profile's `manifests:` are applied before every gate. The schedule (`problems:`, ticks, scored
expressions, agent) is not changed.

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

Fill in every `<placeholder>` in `profile.yaml`. The template header lists what to collect for
each one and the one-time setup: free NodePorts, image pins that name the registry, and the Online
Boutique and Train Ticket NodePorts. A profile that still holds a placeholder is refused.
