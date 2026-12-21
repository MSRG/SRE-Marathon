# Chaos Mesh chart pin

- Repository: `https://charts.chaos-mesh.org`
- Chart: `chaos-mesh/chaos-mesh`
- Chart/application version: `2.8.3`
- Archive SHA-256: `c96a2d6490c1fbb0693e18b04e2ab6f60ca45046c64e98ca774f72ac1eaf2a47`
- Verified: 2026-08-01

The dashboard, bundled DNS server, and bundled Prometheus integration are disabled. The controller
runs on the neutral control-plane node; the privileged daemon runs only on worker nodes because it
must enter their container and network namespaces. Chaos resources and controller state live in
`fault-control`, which the agent telemetry collector and its RBAC cannot read.
