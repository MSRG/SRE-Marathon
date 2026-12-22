# Local kind cluster

`cluster.yaml` defines the `mirage` cluster. `scripts/env/interzone_latency.sh` applies the zone topology defined in `topology.py`.

- Each zone (`z-a` and `z-b`) has two workers. The control plane has no zone label.
- `scripts/env/up.sh` installs Calico as the CNI plugin. The kind configuration sets `disableDefaultCNI: true`.
- `coredns-neutral-patch.yaml` assigns both CoreDNS replicas to the control plane to maintain DNS availability during zone drains.
- A host reboot clears the etcd data in `/dev/shm/mirage-etcd`. Rebuild the cluster with `scripts/env/up.sh` after rebooting.
- The control plane sets the kubeadm API timeout to four minutes.
- `scripts/env/up.sh` records the host’s kind version and node image in `VERSIONS.md` on each run.
