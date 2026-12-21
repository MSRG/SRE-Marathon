# `scripts/` — repo tooling

Small tools that keep the repository and the local environment honest. Read this file to learn
what each one does and when to reach for it. Everything here is run from the repo root.

## Repo tools

| Script | What it does |
|---|---|
| `gen_schemas.py` | Regenerates the JSON Schemas under `scoring/schema/` from the record models in `scoring/records.py`. The schemas are generated artifacts; edit the models, then rerun this. |
| `compare_metrics.py` | Puts several scorings of the same bundles side by side as a Markdown table. Every figure is copied out of a scorer-written document; nothing is computed here. |
| `check_reference_bundle.py` | Decides whether an agentless bundle is fit to be the no-action reference the degradation ratio normalizes a whole release against, before `harness.render_release --refs-from` is run on it. |
| `run_e2e.py` | One command for the whole live end-to-end: cluster up, telemetry, Director injection, a scored agent run, and scoring, under a hard dollar cap (`--max-usd`). `--mode continuous` is the default; `--dry-run` prints the plan and touches nothing. `harness/schedules/run-storm.sh` calls it with `--skip-up --skip-down`. Release certification (`harness.certify`) runs only with `--certify`; the pipeline does not use it. |
| `run_matrix.py` | Expands `baselines/configs/matrix.yaml` into one episode per agent-backend-seed cell and runs them. `--list` prints the cells; `--dry-run` runs every cell against the stub world. |
| `agent_images.py` | Builds the isolated container images the agents run in (`marathon-agent-<name>:dev`), each from its own minimal build context so nothing harness-side can be copied in by mistake. `--list` names them. |
| `build_opsmem_seed.py` | Builds the frozen long-term-memory seed the OpsMem baseline starts every run from, out of public documentation, into `baselines/opsmem/seed/`. |
| `transcript.py` | Records each model exchange an offline build makes, keyed by a hash of the request, and replays it without a credential. `build_opsmem_seed.py` uses it. |
| `vendor_harnesses.py` | Verifies each evaluation-harness archive under `third_party/` against its upstream commit hash and extracts it. Idempotent; `--check` verifies without extracting. |
| `build_problem_library.py` | Generates the oracle library rows from the fault-card pool, so every schedulable card has a problem a run can draw. `--write` commits the result; without it the diff is printed. |
| `library_counts.py` | Counts the problem libraries by application and root-cause category, and the sweep ledgers by verdict, so a reported count is copied from this output rather than typed. |
| `gen_cards.py` | Writes one candidate fault card and library row per portable family and eligible deployment of an application (`--app astro\|ob\|tt`). Candidates only: nothing here claims a card works. |
| `gen_app_patch_cards.py` | Writes a card and a library row for every Online Boutique and Train Ticket update patch under `problems/`, through `faults.app_patches`, so nothing about a patch is restated by hand. |
| `sweep_cards.py` | Injects and reverts every card of a library against the live cluster and records the four verdicts admission needs: the fault injected, a symptom appeared, the revert restored health, and the alerts that fired. `--admit` promotes what it measured; `--apply-admissions` banks what a stopped sweep already earned, with no cluster. |

## Environment tools (`env/`)

These manage the two-zone cluster the live harness records against. `make env` runs the preflight.

| Script | What it does |
|---|---|
| `env/check.py` | Host preflight: required tools, versions, and the resource floor. Never installs anything. |
| `env/up.sh` | Brings up the two-zone kind cluster. Non-destructive and safe to re-run. With no arguments it loads and deploys every pinned application; `up.sh as`, `up.sh ob`, or `up.sh tt` loads and deploys only the ones named. |
| `env/port-forward.sh` | Starts, stops, or reports the kubectl port-forward sessions the harness expects (`start` / `stop` / `status`). |
| `env/interzone_latency.sh` | Applies the inter-zone latency shaping. |
| `env/reset.sh`, `env/down.sh` | Reset or tear down the cluster. Destructive; both refuse to run without `--yes`. |
| `env/quiet_then.sh` | The quiet gate: waits until an application's alerts have cleared and its deployments are all available, then launches a command detached. Nothing may be injected into a namespace that is already unhappy — an alert firing when a measurement starts is baseline noise, and the fault measured behind it reads as firing none. |
| `env/quiet.sh`, `env/noisy.sh` | Quiet observation mode scales the Locust workload and the HA probes to zero so a person can watch one request at a time; `noisy.sh` restores them. |
| `env/evacuate.sh`, `env/restore-zone.sh` | Cordon and drain one site's owner zone so the router moves it to warm DR, and the controlled failback. `env/site_ops.py` holds the shared logic. |
| `env/orbit-5xx-fixture.sh` | Breaks and restores one frontend environment variable to produce a reproducible 5xx fixture for exercising the ORBIT baseline. |

### On a cluster of real machines

Two of those scripts assume the nodes are containers on this host. Their twins assume the opposite:
that the cluster is provisioned once and outlives every run, so nothing creates or destroys a node.
Set `MIRAGE_KUBE_CONTEXT` to the intended kubectl context and `MIRAGE_REGISTRY` to a registry
the nodes can pull from. Keep deployment-specific values in your local environment.
Inter-zone latency and the `slow-dependency` / `lossy-dependency` sidecars need
`mirage/netem:alpine3.20-iproute2` (Alpine 3.20 with `iproute2`). Build it as the repository
README describes, push `$MIRAGE_REGISTRY/mirage/netem:alpine3.20-iproute2`, or set
`MIRAGE_NETEM_IMAGE`.

| Script | What it does |
|---|---|
| `env/up-remote.sh` | Deploys the stack onto an existing kubeadm cluster. Refuses to run against an unexpected kubectl context. |
| `env/interzone_latency_remote.py` | Applies the same netem plan through a DaemonSet rather than `docker exec`, so it survives a node reboot. |

`env/check.py` covers both: `MARATHON_ENV=kubeadm` drops the Docker and kind checks, which measure a
host that contributes nothing to such a cluster, and reads headroom from the nodes instead.

Images reach these nodes by being pulled rather than by `kind load`, so
`envs/apps/astronomy-shop/build_images.py --registry HOST` publishes them and records the registry in the pin.
On a remote cluster, `kubectl apply -f envs/apps/second-app-nodeports.yaml` publishes Online Boutique
and Train Ticket (30083/30084 on the primary sites, 30085/30086 on the other sites). Astronomy Shop
is reached through `mirage-site-router`.
Build on a host of the cluster's own architecture — images of the wrong one do not start.
