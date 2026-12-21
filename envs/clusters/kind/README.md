# envs/clusters/kind

Cluster name `mirage`. `cluster.yaml` is the kind config. `topology.py` is the zone layout that
`scripts/env/interzone_latency.sh` applies.

- 4 workers, zones `z-a` and `z-b` (2+2). The control plane has no zone label.
- Calico is the CNI (`disableDefaultCNI: true` in the kind config). `scripts/env/up.sh` installs it.
- `coredns-neutral-patch.yaml` pins both CoreDNS replicas to the control plane, so DNS stays up when a worker zone is drained.
- etcd data is on `/dev/shm/mirage-etcd`. A host reboot empties that path; rebuild the cluster with `scripts/env/up.sh`.
- The control plane sets kubeadm's API-call timeout to 4 minutes.
- `scripts/env/up.sh` writes `VERSIONS.md` with the kind release and node image of the host it last ran on.
