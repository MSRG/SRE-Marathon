# Repository scripts

Run all scripts from the repository root.

## Development and evaluation

| Script | Purpose |
|---|---|
| `gen_schemas.py` | Regenerates JSON Schemas in `scoring/schema/` after changes to the record models in `scoring/records.py`. |
| `compare_metrics.py` | Compares multiple scoring results for the same bundles in a Markdown table using the original scorer outputs. |
| `check_reference_bundle.py` | Validates an agentless bundle as the release’s degradation reference before `harness.render_release --refs-from`. |
| `run_e2e.py` | Runs cluster setup, telemetry, fault injection, agent evaluation, and scoring with a spending limit (`--max-usd`). The default is `--mode continuous`. Use `--dry-run` to preview the plan. `harness/schedules/run-storm.sh` passes `--skip-up --skip-down`. Release certification (`harness.certify`) requires `--certify` and is outside the standard pipeline. |
| `run_matrix.py` | Runs each agent, backend, and seed combination in `baselines/configs/matrix.yaml`. Use `--list` to display combinations or `--dry-run` to test them in a simulated environment. |
| `agent_images.py` | Builds `marathon-agent-<name>:dev` images from isolated contexts that exclude harness files. Use `--list` to list images. |
| `build_opsmem_seed.py` | Generates the fixed initial OpsMem memory in `baselines/opsmem/seed/` from public documentation. |
| `transcript.py` | Records model exchanges by request hash for offline replay without credentials. Used by `build_opsmem_seed.py`. |
| `vendor_harnesses.py` | Verifies upstream commit hashes and extracts archives under `third_party/`. Safe to repeat. Use `--check` for verification only. |
| `build_problem_library.py` | Generates oracle library entries for schedulable fault cards. Prints a diff unless `--write` is specified. |
| `library_counts.py` | Counts problems by application and root-cause category and summarizes sweep verdicts. |
| `gen_cards.py` | Generates unverified candidate cards and library entries for each portable family and eligible deployment (`--app astro\|ob\|tt`). |
| `gen_app_patch_cards.py` | Uses `faults.app_patches` to generate cards and library entries for Online Boutique and Train Ticket patches in `problems/`. |
| `sweep_cards.py` | Injects and reverts each card on the cluster, recording injection success, symptoms, recovery, and alerts. Use `--admit` to promote verified cards or `--apply-admissions` to process saved results offline after an interrupted sweep. |

## Environment tools (`env/`)

These scripts manage the two-zone cluster. Run `make env` to check prerequisites.

| Script | Purpose |
|---|---|
| `env/check.py` | Checks required tools, versions, and minimum host resources without installing software. |
| `env/up.sh` | Creates or updates the two-zone kind cluster. Safe to repeat. Deploys all pinned applications by default. Use `up.sh as`, `up.sh ob`, or `up.sh tt` to select an application. |
| `env/port-forward.sh` | Manages kubectl port forwarding for the harness (`start`, `stop`, `status`). |
| `env/interzone_latency.sh` | Configures inter-zone network latency. |
| `env/reset.sh`, `env/down.sh` | Reset or delete the cluster. Both operations are destructive and require `--yes`. |
| `env/quiet_then.sh` | Starts a detached command once all application alerts have cleared and deployments are available. Pre-existing alerts can mask the effects of a new fault, so wait for a healthy namespace before injection. |
| `env/quiet.sh`, `env/noisy.sh` | Scale the Locust workload and high-availability probes to zero for single-request observation, then restore them with `noisy.sh`. |
| `env/evacuate.sh`, `env/restore-zone.sh` | Cordon and drain the owner zone to redirect traffic to the standby, then perform controlled failback. Both use `env/site_ops.py`. |
| `env/orbit-5xx-fixture.sh` | Temporarily changes a frontend environment variable to reproduce HTTP 5xx errors for ORBIT tests. |

### Existing kubeadm clusters

These scripts use an existing cluster and preserve its nodes across runs. Set `MIRAGE_KUBE_CONTEXT` to the target kubectl context and `MIRAGE_REGISTRY` to a registry accessible to the nodes. Keep deployment settings local.

Inter-zone latency and the `slow-dependency` and `lossy-dependency` sidecars require `mirage/netem:alpine3.20-iproute2` (Alpine 3.20 with `iproute2`). Follow the repository README to build the image. Push it to `$MIRAGE_REGISTRY/mirage/netem:alpine3.20-iproute2` or specify its full reference in `MIRAGE_NETEM_IMAGE`.

| Script | Purpose |
|---|---|
| `env/up-remote.sh` | Deploys to an existing kubeadm cluster after verifying the kubectl context. |
| `env/interzone_latency_remote.py` | Replaces local `docker exec` calls with a DaemonSet to preserve netem settings across node reboots. |

With `MARATHON_ENV=kubeadm`, `env/check.py` skips local Docker and kind checks and measures available resources on the cluster nodes.

Remote nodes pull images from a registry, so `kind load` is unnecessary. Build images on a host with the same architecture as the nodes. `envs/apps/astronomy-shop/build_images.py --registry HOST` publishes the images and records the registry in the image pin.

Run `kubectl apply -f envs/apps/second-app-nodeports.yaml` to expose Online Boutique and Train Ticket on ports 30083/30084 at the primary sites and 30085/30086 at the secondary sites. Astronomy Shop uses `mirage-site-router`.
