<div align="center">

<h1>SRE-Marathon: A Continuous, Change-Driven Benchmark for Autonomous Site Reliability Agents</h1>

<h3>🎉 Accepted by ICLR'27</h3>

[![Overview](https://img.shields.io/badge/%F0%9F%94%8D-Overview-blue?style=flat-square)](#overview)
[![Quick Start](https://img.shields.io/badge/%F0%9F%9A%80-Quick%20Start-blue?style=flat-square)](#quickstart)
[![Agents](https://img.shields.io/badge/%F0%9F%A4%96-Agents-blue?style=flat-square)](#agents)
[![Docs](https://img.shields.io/badge/%F0%9F%93%96-Docs-blue?style=flat-square)](https://sre-marathon.com/docs)
[![Contributing](https://img.shields.io/badge/%F0%9F%A4%9D-Contributing-blue?style=flat-square)](./CONTRIBUTING.md)
[![Website](https://img.shields.io/badge/%F0%9F%8C%90-Website-blue?style=flat-square)](https://sre-marathon.com)
[![Leaderboard](https://img.shields.io/badge/%F0%9F%8F%86-Leaderboard-blue?style=flat-square)](https://sre-marathon.com/leaderboard)
[![Fault Catalog](https://img.shields.io/badge/%F0%9F%97%82%EF%B8%8F-Fault%20Catalog-blue?style=flat-square)](https://sre-marathon.com/catalog)
[![Slack](https://img.shields.io/badge/-Slack-4A154B?style=flat-square&logo=slack&logoColor=white)](https://sre-marathon.slack.com)
[![arXiv](https://img.shields.io/badge/arXiv-2609.33023-b31b1b?style=flat-square&logo=arxiv&logoColor=white)](https://arxiv.org/abs/2609.33023)

</div>

<h2 id="overview">🔍 Overview</h2>

**SRE-Marathon** is a benchmark for researchers and engineers building autonomous site reliability engineering (SRE) agents. It tests how well an agent can keep a live Kubernetes application running as code changes, configuration errors, and infrastructure failures trigger overlapping incidents.

During a run, your agent receives updated alert history at regular intervals and keeps its workspace between invocations. It must decide which alerts belong together, trace them to their cause, and deploy a fix while new alerts keep arriving.

This repository includes three microservice applications, a fault injector, [baseline agents](#agents), and tools for running and scoring experiments. Follow the [Quick Start](#quickstart) to run a single fault with a baseline agent, then use the same fault schedule across agents to compare how quickly they diagnose and repair faults, how much service degrades, and what each run costs.

![SRE-Marathon System Overview](artifacts/SRE_Marathon.png)

- **Live multi-microservice environments:** [Astronomy Shop](envs/apps/astronomy-shop) (20 services across two emulated Kubernetes zones with replication and failover), [Online Boutique](envs/apps/online-boutique) (11 services), and [Train Ticket](envs/apps/train-ticket) (41 workloads) under continuous load with Prometheus, Jaeger, and Loki telemetry.
- **700-fault change-driven & chaos catalog:** 224 curated code bugs, 203 configuration bugs, and 273 chaos tests injected along seeded, production-calibrated schedules with overlapping active faults ([browse the Fault Catalog](https://sre-marathon.com/catalog)).
- **Deterministic, judge-free evaluation:** Every run produces a sealed bundle scored offline via **Marathon-Score** (ordered credit across correlation, localization, and repair), service degradation, intervention risk, MTTD/MTTL/MTTR, and metered cost ([explore the Leaderboard](https://sre-marathon.com/leaderboard) · [submit an agent](https://sre-marathon.com/submit)).

<h2 id="quickstart">🚀 Quick Start</h2>

### 0. System Requirements and Prerequisites

SRE-Marathon runs a multi-node Kubernetes cluster locally using [kind](https://kind.sigs.k8s.io/). The table lists the minimum requirements and the configuration used in our experiments.

| Component | Tested configuration | Minimum requirements |
|---|---|---|
| Operating system | Ubuntu 25.04 (VM) | — |
| CPU | 16 vCPUs | 8 vCPUs |
| Memory | 32 GB | 24 GB available to Docker |
| Disk space | 300 GB | — |
| Docker | 28.2.2 (with Compose v2 and Buildx) | ≥ 20.10 |
| kind | 0.33.0 | ≥ 0.20 |
| kubectl | 1.37.0 | ≥ 1.28 |
| Helm | 3.22.0 | ≥ 3.12 |
| Python | 3.13 | ≥ 3.12 |
| uv | 0.12 | — |
| Additional tools | `make`, `git` | — |

On a new Ubuntu VM, complete these steps before running the benchmark.

**1. Configure Docker permissions**

Add your user to the `docker` group to run Docker commands without `sudo`.

```bash
sudo usermod -aG docker $USER
```

Log out and back in for the changes to take effect. If you are using VS Code Remote SSH, restart the remote VS Code server and reconnect.

**2. Increase inotify limits**

Multi-node kind clusters can exceed the default Linux inotify limits. Run the following commands to increase them.

```bash
echo "fs.inotify.max_user_instances=1024"  | sudo tee    /etc/sysctl.d/99-kind.conf
echo "fs.inotify.max_user_watches=1048576" | sudo tee -a /etc/sysctl.d/99-kind.conf
sudo sysctl --system
```

**3. Verify your environment**

After cloning the repository in the next section, run the environment check from the repository root.

```bash
python3 scripts/env/check.py --host-only
```

This script checks for missing dependencies, verifies that Docker is running, and confirms that sufficient CPU and memory are available.

### 1. Clone the repository and install dependencies

Clone the repository, install the Python dependencies with `uv`, and run the test suite. The tests do not require a Kubernetes cluster.

```bash
git clone https://github.com/MSRG/SRE-Marathon.git
cd SRE-Marathon
uv sync
make test
```

#### Application source code

SRE-Marathon builds container images from the application source code included in [`third_party/SRE-Marathon-services/`](third_party/SRE-Marathon-services/). These versions include the code changes used to reproduce faults during benchmark runs.

All paths in the table are relative to `third_party/SRE-Marathon-services/`.

| Application | Source directory | Commit | Commit metadata |
|---|---|---|---|
| Astronomy Shop (OpenTelemetry Demo fork) | `astronomy-shop/` | `fb4c5b04` | `astronomy-shop/SOURCE_COMMIT` |
| Online Boutique | `online-boutique/` | `ef3aa8d7` | `SOURCE_COMMIT` |
| Train Ticket | `train-ticket/` | `ef3aa8d7` | `SOURCE_COMMIT` |

For each source tree included in the repository, [`harness/source_tree.py`](harness/source_tree.py) reads the full commit ID from `SOURCE_COMMIT` and checks the files against the hash recorded in `SOURCE_TREE`.

To use a local Git checkout, set `MIRAGE_FORK_REPO` to the Astronomy Shop repository path or `MIRAGE_SERVICES_REPO` to the root of the shared Online Boutique and Train Ticket repository.

### 2. Build the application images

The [Quick Start](#quickstart) uses Astronomy Shop. You can skip the commands for Online Boutique and Train Ticket.

By default, the build fails if the application source contains local modifications. During deployment, `deploy.py` uses `image-pin.json` to select the image versions.

```bash
mkdir -p /dev/shm/mirage-etcd                                         # etcd data dir; cluster.yaml mounts it
kind create cluster --config envs/clusters/kind/cluster.yaml          # two-zone cluster "mirage", about a minute
uv run python envs/apps/astronomy-shop/build_images.py                # about 20 min on 16 vCPU; build, kind-load, writes image-pin.json
uv run python envs/apps/online-boutique/build_images.py --build-only  # optional
uv run python envs/apps/train-ticket/pin_images.py --pull-only        # optional; pulls the pinned digests
```

For `slow-dependency` and `lossy-dependency` faults, build and load the required sidecar image before running `up.sh`.

```bash
docker build -t mirage/netem:alpine3.20-iproute2 - <<'EOF'
FROM alpine:3.20
RUN apk add --no-cache iproute2
EOF
kind load docker-image mirage/netem:alpine3.20-iproute2 --name mirage   # about a minute
```

If your cluster pulls images from a registry, push the sidecar image to `$MIRAGE_REGISTRY/mirage/netem:alpine3.20-iproute2`. To use a different image location, specify the full image name and tag in the `MIRAGE_NETEM_IMAGE` environment variable.

### 3. Deploy the application and configure port forwarding

`up.sh` creates the kind cluster if needed, installs Calico, configures inter-zone latency, and loads the pinned images. It also deploys the telemetry stack (Prometheus, OpenTelemetry Collector, Loki, Jaeger, and Alertmanager).

```bash
MARATHON_ALERT_INFRASTRUCTURE=1 MARATHON_ALERT_APPLICATION=1 bash scripts/env/up.sh as
bash scripts/env/up.sh ob      # Optional: Online Boutique
bash scripts/env/up.sh tt      # Optional: Train Ticket
python3 scripts/env/check.py   # Verify host resources and cluster health
scripts/env/port-forward.sh start && scripts/env/port-forward.sh status
```

Astronomy Shop runs in two site namespaces with a warm standby in the other zone. The deployment includes a site router and a load generator. Online Boutique and Train Ticket each use a single primary site by default.

Astronomy Shop enables infrastructure and application alerts by default. Set `MARATHON_ALERT_INFRASTRUCTURE=0` or `MARATHON_ALERT_APPLICATION=0` to disable the corresponding alerts. These rules apply only to Astronomy Shop. Before each run, the harness verifies that the active Prometheus rules match the release exactly.

Port forwarding exposes Prometheus at `127.0.0.1:9090` and the Astronomy Shop frontend at `127.0.0.1:8080`. See [port mappings for Online Boutique and Train Ticket](faults/README.md#select-an-experiment).

### 4. Configure the model provider

Create a Git-ignored `.env` file in the repository root using [`.env.example`](.env.example) as a template. The following example uses Amazon Bedrock’s OpenAI-compatible API.

```text
MARATHON_PROVIDER=bedrock_mantle
MARATHON_MODEL_ID=moonshotai.kimi-k2.5      # Default Bedrock model
MARATHON_BEDROCK_REGION=<region>
AWS_BEARER_TOKEN_BEDROCK=<key>
# Optional endpoint override. The proxy replaces {region} with MARATHON_BEDROCK_REGION.
# MARATHON_BEDROCK_MANTLE_URL=https://bedrock-runtime.{region}.amazonaws.com/openai/v1
```

Choose a model available to your account. For other providers and their required credentials, see [`PROVIDERS`](harness/providers.py).

The metering proxy stores provider credentials, enforces the spending limit, and logs each request. Agents connect to the proxy through the Anthropic Messages, OpenAI Chat Completions, or OpenAI Responses API. For models without listed prices, the proxy reports token usage and records cost as `null`.

### 5. Build the agent images

Each agent runs in a separate container. Docker build contexts exclude run bundles, the problem library, and ground truth data.

The Quick Start uses ReAct, which requires only the `inrepo` image. Rebuild this image after modifying `baselines/`.

```bash
uv run python scripts/agent_images.py inrepo
```

To build all agent images, download and verify the external dependencies first. The build script tags each image as `marathon-agent-<name>:dev`.

```bash
uv run python scripts/vendor_harnesses.py --fetch
uv run python scripts/agent_images.py --list
uv run python scripts/agent_images.py
```

Only Keep, Codex, OpenSRE, and Claude Code require the files below. For manual installation, save the files at the specified paths and run `uv run python scripts/vendor_harnesses.py` to verify the pinned commits or binary checksums and extract the archives.

| Local path                                                        | Download URL                                                                                                                                  |
| --------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| `third_party/keep-0.54.3.zip`                                   | `https://github.com/keephq/keep/archive/refs/tags/v0.54.3.zip`                                                                            |
| `third_party/codex-bin-0.154.0/codex-x86_64-unknown-linux-musl` | `https://github.com/openai/codex/releases/download/rust-v0.154.0/codex-x86_64-unknown-linux-musl.tar.gz` (extract the binary) |
| `third_party/opensre-0.1.2026.9.12.zip`                         | `https://github.com/Tracer-Cloud/opensre/archive/refs/tags/v0.1.2026.9.12.zip`                                                            |
| `third_party/claude-code-2.1.273/claude`                        | `https://downloads.claude.ai/claude-code-releases/2.1.273/linux-x64/claude`                                                               |

The `inrepo`, `orbit`, and `opsmem` images build without these files. During the build, OpsMem downloads `BAAI/bge-small-en-v1.5` (about 130 MB) from Hugging Face and verifies each file’s SHA-256 checksum. OpsMem requires no access to Hugging Face at runtime.

### 6. Generate a benchmark release

A release defines the fault evaluation criteria, Prometheus alert rules, and service routes for an experiment. You can generate it offline.

The [single-fault example](harness/configs/eval/single-injection-sample.yaml) uses the `netem` sidecar to introduce network latency on the `currency` service for 480 seconds. The harness invokes ReAct five times at 120-second intervals. The command below reuses the Astronomy Shop route map.

```bash
uv run python -m harness.render_release \
  --config harness/configs/eval/single-injection-sample.yaml \
  --release-dir releases/single-injection-sample \
  --routes releases/astro-storm-r2/routes.json
```

The command writes `release.json`, `rules.json`, fault predicates, `routes.json`, and `aliases.json` to `releases/single-injection-sample/`. Use `--force` only if the release has never been used for scoring. Conflicting aliases cannot be overwritten.

A subsequent run without an agent records baseline service degradation in `refs.json`. This value is the denominator of the degradation ratio and does not affect Marathon-Score.

To configure a different fault, copy the sample YAML, assign new `run_id` and `release_id` values, and update `problems` with the fault parameters from the [Astronomy Shop fault library](harness/configs/problems/library-as.yaml). Specify `onset_s` and `duration_s`, then generate the release using the new configuration and directory.

For multiple faults, use the scheduler to generate the configuration.

```bash
uv run python -m harness.schedule \
  --library harness/configs/problems/library-as.yaml \
  --template harness/configs/eval/single-injection-sample.yaml \
  --out <your.yaml> --n <count> --seed <seed> \
  --run-id <your-run-id> --release-id <your-release-id> --taxonomy-mix
```

`--taxonomy-mix` targets the fault category proportions defined in the taxonomy, subject to resource conflicts. `--duration-offset-s 240` adds four minutes to each fault before rounding up to the next tick. With a positive offset, the scheduler cannot shorten faults, so fewer than `--n` may fit within the experiment.

The [seed 8 example](harness/configs/eval/storm-astro-seed8.yaml) covers 48 distinct faults over 90 minutes. Each injection lasts 12 minutes. To reproduce the schedule, use this file as `--template` with `--n 60 --seed 8 --taxonomy-mix`. The [corresponding release](releases/astro-storm-r2/) requires a run without an agent to establish the baseline.

To compare agents, keep the schedule fixed and update `agent_id` and the `agent` configuration for each run. Specify the image, command, timeout, and budget. The seed 8 example uses ReAct with `marathon-agent-inrepo:dev`, a 110-second timeout per turn, and an $8 budget.

See [Online Boutique and Train Ticket](faults/README.md#select-an-experiment) for their fault libraries and validation requirements.

### 7. Run and score the single-fault experiment

`sample_run.sh` injects the same fault twice, first without an agent to measure baseline degradation, then with ReAct to evaluate its response. The script restarts `currency` before each run. Keep port forwarding active and configure the model in `.env`.

```bash
bash harness/schedules/sample_run.sh harness/configs/eval/single-injection-sample.yaml   # about 20 min
```

The script saves both runs under `runs/`, writes the baseline to `releases/single-injection-sample/refs.json`, and records the agent’s scores in `runs/single-injection-sample.metrics.json`.

To run another baseline on the host, append `--agent runbook`, `--agent rag`, or `--agent orbit`. Use a new `run_id` for repeat runs. To stop early, send `SIGTERM` to `sample_run.sh` so the harness can revert the fault.

### 7.1. Run multi-fault experiments

Use `run-storm.sh` to evaluate agents on the same fault schedule. The [seed 8 configuration](harness/configs/eval/storm-astro-seed8.yaml) uses the `astro-storm-r2` release.

```bash
bash harness/schedules/run-storm.sh harness/configs/eval/storm-astro-seed8.yaml            # auto
bash harness/schedules/run-storm.sh harness/configs/eval/storm-astro-seed8.yaml null       # reference only
bash harness/schedules/run-storm.sh harness/configs/eval/storm-astro-seed8.yaml scored     # agent run only
```

- `auto` (default) generates a baseline if the release lacks one for this seed, then runs and scores the agent.
- `null` runs the experiment without an agent and saves the baseline to `releases/<release>/refs.json`.
- `scored` evaluates the agent against the existing baseline and writes `runs/<run_id>.metrics.json`.

Use `--agent` with `runbook`, `react`, `rag`, or `orbit` to select a baseline agent. Add `--fresh-run` to generate a unique run ID for repeat evaluations.

Before each run and after recovery, the cluster must pass two consecutive health checks one minute apart. For Astronomy Shop, the runner verifies the deployed versions, router connectivity, and standby readiness. Failover controllers must be disabled, with no active faults or application alerts.

The seed 8 configuration measures `request_rate` as the median of five-minute frontend request rates over the past hour. Missing samples count as zero, so a new cluster may take over 30 minutes to reach the default threshold of 0.5 requests per second. Health checks time out after four hours by default (`GATE_TIMEOUT_S=14400`).

After each run, the runner restores site routing and standby replicas, then restarts the Kafka consumers and load generator. If execution or recovery fails, resolve the error and verify cluster health with `--check` before continuing.

For kind, `--recreate-cluster` rebuilds `mirage` before each run and skips in-place recovery. **This deletes cluster data** but preserves results on the host and leaves the final cluster available for inspection. For kubeadm, use `--cluster <name>` to select a [cluster profile](envs/clusters/README.md).

Use `nohup` to keep the runner active after logout. Jaeger’s Badger database can grow by about 5 GB per day and slow down `/api/dependencies` queries. To clear it between runs, archive required traces, scale Jaeger to zero replicas, clear `/mnt/data/badger` on its persistent volume, restore one replica, and restart port forwarding.

### 8. Aggregate evaluation results

Generate a leaderboard from the single-fault experiment’s metrics.

```bash
uv run python -m analysis runs/single-injection-sample.metrics.json --out runs/single-injection-sample.aggregate
cat runs/single-injection-sample.aggregate/tables/leaderboard.csv    # a few seconds
```

For each fault, the agent earns one-third credit for correlation, another third for localization, and the final third for repair. Stages count only in that order. [Marathon-Score](analysis/marathon.py) averages the credit across all injected faults and scales it to 100. Attempting a forbidden operation halves the run’s score.

To compare runs, pass their metrics files to the same command.

```bash
uv run python -m analysis runs/storm-astro-seed8*.metrics.json --out runs/seed8.aggregate
cat runs/seed8.aggregate/tables/leaderboard.csv        # results.json + headline, leaderboard, problems, curves, ablations, degradation, excluded_runs
```

The analysis groups runs by agent and configuration. It rejects duplicate seeds within a group and runs from different releases. To populate the degradation table, use `--index` to label the agentless run as `no-action`. See the [analysis guide](analysis/README.md) for an example.

For publication, package the aggregate results, run bundles, metrics files, configurations, and benchmark release in a single ZIP archive.

<h2 id="agents">🤖 Agents and baselines</h2>

The benchmark covers 11 methods across two tracks. The [in-repository baselines](baselines/README.md) include adaptations of COCA and OpsMem. The external track uses adapters to run unmodified, version-pinned agents from verified releases.

The repository also includes `keep-rules`, a rules-only variant of Keep omitted from the paper. The ReAct prompt has changed since the published experiments, so current runs may produce different results.

| Method | Agent ID (`agent_id`) | Description | Uses an LLM |
|---|---|---|---|
| Null | `null` | Measures baseline service degradation without intervention. | No |
| Runbook | `runbook` | Maps alert names to predefined recovery actions. | No |
| ReAct | `react` | Alternates between reasoning and tool calls to investigate and resolve incidents. | Yes |
| RAG | `rag` | Ranks relevant telemetry and selects an action once per tick. | Yes |
| ORBIT | `orbit` | Uses a goal-driven control loop to coordinate investigations and repairs. | Yes |
| COCA | `coca` | Maps logs to source code and reconstructs execution paths to diagnose faults. | Yes |
| OpsMem | `opsmem` | Matches the current incident graph against stored failure patterns. | Yes |
| OpenSRE | `opensre` | Accesses benchmark tools through an MCP adapter for OpenSRE. | Yes |
| Keep-agent | `keep-agent` | Correlates alerts with Keep’s rules and uses an LLM to select a response. | Yes |
| Codex | `codex` | Runs the OpenAI Codex CLI through the metering proxy’s Responses API. | Yes |
| Claude Code | `claude-code` | Runs Claude Code through the metering proxy’s Messages API. | Yes |

The [seed 8 configuration](harness/configs/eval/storm-astro-seed8.yaml) uses `astro-storm-r2` for scoring. The runner generates baseline measurements and agent metrics during evaluation.

| Release | Application | Seed | Fault injections | Model |
|---|---|---|---|---|
| `astro-storm-r2` | Astronomy Shop | 8 | 59 | Selected through `.env` or runner overrides |

<h2 id="docs">📖 Documentation</h2>

Explore the [online documentation](https://sre-marathon.com/docs), [interactive leaderboard](https://sre-marathon.com/leaderboard), and [fault catalog](https://sre-marathon.com/catalog).

- **Evaluation** — [Offline scoring](scoring/README.md) and [Marathon-Score aggregation](analysis/README.md)
- **Agents** — [Baseline implementations](baselines/README.md) and [experiment runner, tools, and metering proxy](harness/README.md)
- **Faults** — [Fault injection](faults/README.md) and [code and configuration changes](faults/change_induced/README.md)
- **Setup** — [Clusters, applications, and telemetry](envs/README.md) and [benchmark releases](releases/README.md)
- **Development** — [Repository scripts](scripts/README.md), [offline tests](tests/README.md), and [contribution guidelines](CONTRIBUTING.md)

<h2 id="layout">🗂️ Repository Layout</h2>

```text
.
├── scoring/            offline scoring from a sealed bundle and a release
│   ├── metrics/          correlation, localization, repair, risk, and degradation metrics
│   └── schema/           shared recorder and scorer schema
├── analysis/           result aggregation, tables, and Marathon Score (marathon.py)
├── harness/            episode execution, fault scheduling, recording, tool authorization,
│   │                   model metering, and release generation
│   ├── configs/
│   │   ├── eval/         Astronomy Shop storm configuration (storm-astro-seed8.yaml)
│   │   ├── templates/    site templates for Online Boutique and Train Ticket
│   │   ├── problems/     problem libraries for the scheduler
│   │   └── drill/        single-fault integration check
│   └── schedules/        sample_run.sh for paired runs and run-storm.sh for multi-fault experiments
├── faults/             fault cards and actuators
│   ├── patch_campaign/   image builds, loading, and rollouts for code patches
│   ├── cards-as/         Astronomy Shop cards      ├── cards-ob/  Online Boutique cards
│   ├── cards-tt/         Train Ticket cards        ├── sample_run/  sample schedules for the Director
│   └── change_induced/   source and configuration changes by problem
│       ├── astronomy_shop/   UPD-*          ├── online_boutique/  OB-UPD-*
│       ├── train_ticket/     TT-UPD-*       ├── base/             earlier source and configuration examples
│       └── tools/            build_update_image.sh for patched images
├── baselines/          agent implementations
│   ├── runbook/  react/  rag/  orbit/  coca/  opsmem/     local baselines
│   ├── keep_agent/  codex/  claudecode/  opensre/         adapters for the external harnesses
│   ├── common/           shared tool sessions, clock, workspace, and agent contract
│   ├── images/           one Dockerfile per agent image (marathon-agent-<name>:dev)
│   └── configs/          the evaluation matrix
├── envs/               deployment environments
│   ├── clusters/         kind/ (the two-zone default), kubeadm/<name>/ profiles, the template
│   ├── apps/             astronomy-shop, online-boutique, train-ticket
│   ├── telemetry/        Prometheus, collector, Loki, Jaeger, Alertmanager, the alert rules
│   └── chaos/            Chaos Mesh, for injected faults
├── releases/           frozen scoring inputs: problems, rules, routes, aliases, refs.json
│   ├── astro-storm-r2/
│   ├── ob-storm-r2/
│   └── tt-storm-r2/
├── scripts/            agent images, external dependencies, run_e2e, and library generation
│   └── env/              cluster setup, validation, port forwarding, and zone recovery
├── tests/
│   └── smoke/            offline checks: packages import, CLIs start, configs and releases parse
├── third_party/
│   ├── SRE-Marathon-services/     the application sources, each an export of one commit (SOURCE_COMMIT)
│   │   ├── astronomy-shop/          the Astronomy Shop fork
│   │   ├── online-boutique/         Online Boutique
│   │   └── train-ticket/            Train Ticket
│   ├── sregym/                    pinned SREGym source
│   └── keep-*/ codex-*/ claude-code-*/ opensre-*/   external dependencies (untracked, hash-verified)
├── runs/               run bundles, metrics, and logs (Git-ignored)
├── artifacts/          benchmark overview figure
├── CONTRIBUTING.md     commit, PR, review, and benchmark-integrity rules
├── LICENSE  LICENSE-DATA  NOTICE
├── Makefile  pyproject.toml  uv.lock  .env.example
└── README.md           this file
```

<h2 id="community">💬 Community and collaboration</h2>

- **Slack:** Join the SRE-Marathon community on [Slack (`sre-marathon.slack.com`)](https://sre-marathon.slack.com).
- **Leaderboard & Submissions:** Explore current results at [sre-marathon.com/leaderboard](https://sre-marathon.com/leaderboard) and submit sealed run bundles via [sre-marathon.com/submit](https://sre-marathon.com/submit).
- **Discussions & Contact:** Propose fault packs or discuss benchmark protocols on [GitHub Discussions](https://github.com/MSRG/SRE-Marathon/discussions), or email [`contact@sre-marathon.com`](mailto:contact@sre-marathon.com).

<h2 id="citation">📝 Citation</h2>

If you use SRE-Marathon in your work, please cite our paper.

```bibtex
@inproceedings{tian2027sremarathon,
  title         = {{SRE-Marathon: A Continuous, Change-Driven Benchmark for Autonomous Site Reliability Agents}},
  author        = {Tian, Yifang and Bai, Yingjian and He, Yifeng and Chong, Zichun and Gao, Yuanchen and Li, Yiran and Jacobsen, Hans-Arno},
  booktitle     = {The Fifteenth International Conference on Learning Representations (ICLR)},
  year          = {2027},
  eprint        = {2609.33023},
  archivePrefix = {arXiv},
  url           = {[https://sre-marathon.com](https://github.com/MSRG/SRE-Marathon)}
}
```

<h2 id="license">⚖️ License</h2>

The code is licensed under Apache-2.0 ([`LICENSE`](LICENSE)). Releases under `releases/` and fault cards under `faults/cards-as/`, `faults/cards-ob/`, and `faults/cards-tt/` are licensed under CC-BY-4.0 ([`LICENSE-DATA`](LICENSE-DATA)). Code under `third_party/` retains the licenses listed in [`NOTICE`](NOTICE).
