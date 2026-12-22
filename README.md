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

Benchmarks for site reliability engineering (SRE) agents are typically episodic:
one fault is injected, the agent receives an incident task, and its response is scored.
Production operation is not. Incidents surface through noisy alerts, overlap in
time, and often originate from code or configuration changes. We present **SRE-Marathon**, a benchmark for long-horizon, continuous SRE operation. An agent is
invoked at a fixed cadence with cumulative alert history and a persistent workspace
while operating a live two-zone Kubernetes deployment as a fault orchestrator
injects overlapping faults according to a seeded, production-calibrated schedule.
Curated code and configuration changes are deployed through the same build pipeline
available for repair. Each run is recorded into a sealed bundle and scored offline:
Marathon-Score credits each injected fault for ordered progress through correlation, localization, and repair, with all metrics computed deterministically from
recorded system evidence. Across three applications and about sixty faults per
run, the best of ten methods reaches only 41.3 out of 100. Agents often correlate and localize faults, but almost never complete repairs while the faults remain
active.

![SRE-Marathon System Overview](artifacts/SRE_Marathon.png)

- **Live multi-microservice environments:** [Astronomy Shop](envs/apps/astronomy-shop) (20 services across two emulated Kubernetes zones with replication and failover), [Online Boutique](envs/apps/online-boutique) (11 services), and [Train Ticket](envs/apps/train-ticket) (41 workloads) under continuous load with Prometheus, Jaeger, and Loki telemetry.
- **700-fault change-driven & chaos catalog:** 224 curated code bugs, 203 configuration bugs, and 273 chaos tests injected along seeded, production-calibrated schedules with overlapping active faults ([browse the Fault Catalog](https://sre-marathon.com/catalog)).
- **Deterministic, judge-free evaluation:** Every run produces a sealed bundle scored offline via **Marathon-Score** (ordered credit across correlation, localization, and repair), service degradation, intervention risk, MTTD/MTTL/MTTR, and metered cost ([explore the Leaderboard](https://sre-marathon.com/leaderboard) · [submit an agent](https://sre-marathon.com/submit)).

<h2 id="quickstart">🚀 Quick Start</h2>

### 0. The host


|             | Verified on this host                                            | Floor                                                          |
| ----------- | ---------------------------------------------------------------- | -------------------------------------------------------------- |
| Machine     | Ubuntu 25.04 VM, 16 vCPU, 32 GB RAM (24–32 GB free), 300 GB disk | 8 CPU, 24 GB free (`scripts/env/check.py` hard-fails below it) |
| Docker      | 28.2.2 (`docker.io`, `docker-compose-v2`, `docker-buildx`)       | ≥ 20.10                                                        |
| kind        | 0.33.0                                                           | ≥ 0.20                                                         |
| kubectl     | 1.37.0                                                           | ≥ 1.28                                                         |
| helm        | 3.22.0                                                           | ≥ 3.12                                                         |
| Python / uv | 3.13 / uv 0.12                                                   | Python ≥ 3.12                                                  |
| also        | `make`, `git`                                                    |                                                                |


Three things bite on a fresh VM: put your user in the `docker` group and re-login (`sudo usermod -aG docker $USER`; in a VS Code terminal, `pkill -u $USER -f '\.vscode-server'` and reconnect);
raise the inotify limits, or kube-proxy crash-loops on a multi-node kind cluster:

```bash
echo "fs.inotify.max_user_instances=1024"  | sudo tee    /etc/sysctl.d/99-kind.conf
echo "fs.inotify.max_user_watches=1048576" | sudo tee -a /etc/sysctl.d/99-kind.conf
sudo sysctl --system
```

and run `python3 scripts/env/check.py` before anything else: it reports the missing binaries and
the resource floor, and installs nothing.

### 1. The repository, with the application sources inside it

The application images are built from source, not pulled, because the seeded defects live in the
source. The three applications' sources ship under `third_party/SRE-Marathon-services/`, each a
plain export of one commit, named by a `SOURCE_COMMIT` file:

| Tree | Application | Commit, and the file that names it |
|---|---|---|
| `astronomy-shop/` | the Astronomy Shop (the OpenTelemetry Demo fork with the seeded defects) | `fb4c5b04…`, in `astronomy-shop/SOURCE_COMMIT`; the commit `envs/apps/astronomy-shop/image-pin.json` was built from |
| `online-boutique/` | Online Boutique | `ef3aa8d7…`, in the services root's `SOURCE_COMMIT`; the commit both second-application pins record |
| `train-ticket/` | Train Ticket | same |

`harness/source_tree.py` is how every build, pin and deploy script reads them: a tree is either a
git checkout or such an export, and the export reports the commit its file names, is never dirty,
and hashes a subtree the way git would, so the pins verify against it. Set `MIRAGE_FORK_REPO` or
`MIRAGE_SERVICES_REPO` to point a script at a checkout of your own instead.

```bash
git clone https://github.com/MSRG/SRE-Marathon.git SRE-Marathon && cd SRE-Marathon
uv sync && make test        # offline smoke: imports, CLIs, configs, and releases — no cluster needed
```



### 2. Build the application images

The sample in sections 6–8 needs only Astronomy Shop. Online Boutique and Train Ticket are optional.
`image-pin.json` is what `deploy.py` reads; a dirty source tree is refused.

```bash
mkdir -p /dev/shm/mirage-etcd                                         # etcd data dir; cluster.yaml mounts it
kind create cluster --config envs/clusters/kind/cluster.yaml          # two-zone cluster "mirage", about a minute
uv run python envs/apps/astronomy-shop/build_images.py                # about 20 min on 16 vCPU; build, kind-load, writes image-pin.json
uv run python envs/apps/online-boutique/build_images.py --build-only  # optional
uv run python envs/apps/train-ticket/pin_images.py --pull-only        # optional; pulls the pinned digests
```

`slow-dependency` and `lossy-dependency` need a sidecar image. `up.sh` does not load it:

```bash
docker build -t mirage/netem:alpine3.20-iproute2 - <<'EOF'
FROM alpine:3.20
RUN apk add --no-cache iproute2
EOF
kind load docker-image mirage/netem:alpine3.20-iproute2 --name mirage   # about a minute
```

On a cluster that pulls images, push the same tag under `$MIRAGE_REGISTRY`, or set `MIRAGE_NETEM_IMAGE`.

### 3. Bring the environment up

```bash
MARATHON_ALERT_INFRASTRUCTURE=1 MARATHON_ALERT_APPLICATION=1 bash scripts/env/up.sh as
bash scripts/env/up.sh ob      # Online Boutique, if you built it
bash scripts/env/up.sh tt      # Train Ticket, if you pinned it
python3 scripts/env/check.py   # host + cluster preflight, read-only
scripts/env/port-forward.sh start && scripts/env/port-forward.sh status
```

`up.sh` creates the cluster if it is missing, installs Calico and the inter-zone latency, loads
the pinned images, deploys the application into its two site namespaces with a warm standby in
the other zone, deploys the telemetry stack (Prometheus, the collector, Loki, Jaeger, Alertmanager,
the alert rules) and the site router and load generator. Astronomy Shop turns on both alert layers
when `MARATHON_ALERT_*` is unset; set either variable to `0` to turn that layer off. Online Boutique
and Train Ticket leave those Astronomy layers off. A run whose Prometheus rules are not exactly the
release's set is refused before it starts. The port-forwards put Prometheus on
`127.0.0.1:9090` and the frontend on `127.0.0.1:8080`; the harness reads both. Online Boutique and
Train Ticket each deploy as two independent sites, `online-boutique-a`/`-b` and
`train-ticket-a`/`-b`; their forwards are listed in [`faults/README.md`](faults/README.md#select-an-experiment).


### 4. The model route

A `.env` at the repo root, git-ignored. The agent never sees it: it is handed the metering proxy's
URL, and the proxy holds the credential, enforces the dollar budget, and records every call.

```text
MARATHON_PROVIDER=bedrock_mantle            # the OpenAI-wire gateway of the Bedrock account
MARATHON_MODEL_ID=moonshotai.kimi-k2.5      # example model; choose a model supported by your account
MARATHON_BEDROCK_REGION=<region>
AWS_BEARER_TOKEN_BEDROCK=<key>
# MARATHON_BEDROCK_MANTLE_URL=https://bedrock-runtime.{region}.amazonaws.com/openai/v1
# Optional override; {region} uses MARATHON_BEDROCK_REGION. Defaults to the region's mantle endpoint.
```

Leaving `MARATHON_MODEL_ID` unset gives the account's default, Kimi K2.5.
The other backends (`anthropic`, `openai`, `gemini`, `deepseek`, `self_hosted`) and the key
variable each one reads are listed in the `PROVIDERS` table in [harness/providers.py](harness/providers.py).
The proxy serves three wires — Anthropic messages, OpenAI chat completions and OpenAI responses —
so Claude Code and Codex reach the same metered model as everyone else. Cost is only reported for a
model the price table knows; an unpriced model records tokens and a `null` dollar figure, never
zero. `.env.example` is the annotated template.

### 5. The agent images

Every row runs in its own container, built from a context assembled for it so no `COPY` can reach
the bundle, the problem library or the ground truth:

```bash
uv run python scripts/vendor_harnesses.py --fetch  # download what is missing, then hash-check the Keep and OpenSRE drops and the Codex and Claude Code binaries under third_party/
uv run python scripts/agent_images.py --list       # inrepo (Runbook, RAG, ReAct, ORBIT, COCA), keep, codex, claudecode, opsmem, opensre, orbit
uv run python scripts/agent_images.py              # build them all as marathon-agent-<name>:dev
```

The external harnesses are other projects' releases and are not in this repository. Download them
into `third_party/` under exactly these names, then run `vendor_harnesses.py`, which checks each
archive's upstream commit or each binary's SHA-256 against the pin in the script and extracts it:


| Put here                                                        | Download                                                                                                                                  |
| --------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| `third_party/keep-0.54.3.zip`                                   | `https://github.com/keephq/keep/archive/refs/tags/v0.54.3.zip`                                                                            |
| `third_party/codex-bin-0.154.0/codex-x86_64-unknown-linux-musl` | `https://github.com/openai/codex/releases/download/rust-v0.154.0/codex-x86_64-unknown-linux-musl.tar.gz`, extracted (the one file inside) |
| `third_party/opensre-0.1.2026.9.12.zip`                         | `https://github.com/Tracer-Cloud/opensre/archive/refs/tags/v0.1.2026.9.12.zip`                                                            |
| `third_party/claude-code-2.1.273/claude`                        | `https://downloads.claude.ai/claude-code-releases/2.1.273/linux-x64/claude`                                                               |


Only the rows you run need their drop: the `inrepo` image (Runbook, RAG, ReAct, ORBIT, COCA) and the
`opsmem` and `orbit` images build without any of them. COCA and OpsMem are in-repo ports, so there
is nothing to vendor for them; the one thing the `opsmem` build fetches is its embedding model,
`BAAI/bge-small-en-v1.5` (about 130 MB), from Hugging Face at a pinned revision, and the Dockerfile
checks each file's SHA-256 before it enters the image — so that build needs network access to
`huggingface.co` once, and none at run time. Rebuild the `inrepo` image after any change under
`baselines/`: a container runs the code in the image, not in your tree.

### 6. Render one release

A release is the frozen pack one episode is scored against: the problem predicate, the alert
rules that must be loaded, and the route map. Rendering does not touch the cluster. The null run
later writes its measured degradation into `refs.json`; that reference is the denominator of the
degradation ratio reported beside the Marathon Score, not the score itself.

`harness/configs/eval/single-injection-sample.yaml` is a standalone seed7 example:
`dependency-currency-slow-dependency` on `currency` for 480 seconds, agent `react`,
five ticks of 120 seconds. It uses the netem image from section 2. The shipped
`releases/astro-storm-r2/` belongs to the seed8 storm described below. Its routes are the
template for rendering a new Astronomy Shop release.

```bash
uv run python -m harness.render_release \
  --config harness/configs/eval/single-injection-sample.yaml \
  --release-dir releases/single-injection-sample \
  --routes releases/astro-storm-r2/routes.json
```

This writes `releases/single-injection-sample/`: `release.json`, `rules.json`, problem
predicates, `routes.json`, and `aliases.json` copied from `harness/configs/aliases/`. Use `--force` only
for a release that has not been used for scoring; conflicting aliases are never overwritten.

To write your own episode, copy `single-injection-sample.yaml`, change `run_id` and `release_id`,
and replace the `problems` entry with a row from `harness/configs/problems/library-as.yaml`
(`onset_s`, `duration_s`, and that row's fault fields). Render the copy the same way.
Use the scheduler to draw multiple faults into a new episode:

```bash
uv run python -m harness.schedule \
  --library harness/configs/problems/library-as.yaml \
  --template harness/configs/eval/single-injection-sample.yaml \
  --out <your.yaml> --n <count> --seed <seed> \
  --run-id <your-run-id> --release-id <your-release-id> --taxonomy-mix
```

`--taxonomy-mix` aims for the taxonomy's category shares, subject to resource locks.
Add `--duration-offset-s 240` to extend each hold by four minutes before
rounding up to the tick grid. The extended holds participate in resource-lock and episode-horizon
checks; positive offsets disable hold shortening, so fewer than `--n` faults may fit.

`harness/configs/eval/storm-astro-seed8.yaml` is the shipped taxonomy-mixed example:
56 fault injections (48 distinct problem definitions) over 45 ticks of 120 seconds, or 90 minutes.
Every injection is held for 720 seconds. Regenerating with this file as `--template`, `--n 60`,
and `--seed 8` reproduces it. 
It uses `releases/astro-storm-r2/`, whose definitions, rules, routes and aliases are already
present. Its measured null reference must be generated by an agentless run. OB/TT libraries and
their validation requirements are in
[faults/README.md](faults/README.md#select-an-experiment).

An agent **cell** uses the same schedule with `agent_id` and the `agent` block replaced.
The shipped seed8 configuration uses `react`, `marathon-agent-inrepo:dev`, a 110-second
turn timeout and an $8 model budget. Set each comparison cell's image, command and budget explicitly.

### 7. Run the sample once

`sample_run.sh` records the injection twice, without an agent and then with `react`, and
scores the agent run. The model is the one in `.env`. The ports are the ones from section 3.

```bash
bash harness/schedules/sample_run.sh harness/configs/eval/single-injection-sample.yaml   # about 20 min
```

It restarts `currency`, writes the null bundle to `runs/null/single-injection-sample-null/` and
the reference to `releases/single-injection-sample/refs.json`, restarts `currency` again, then
writes `runs/single-injection-sample/` and `runs/single-injection-sample.metrics.json`.
`--agent runbook|rag|orbit` swaps the in-repo baseline. A second run with the same `run_id`
refuses an existing bundle; remove `runs/null/single-injection-sample-null/` and its `.workspace`
first. Stop with SIGTERM to the script. The harness close-out reverts the fault.

### 7.1. A series of experiments

`harness/schedules/run-storm.sh` runs one episode configuration at a time. Use the shipped
seed8 configuration with `astro-storm-r2`; repeat the command with a different agent or run ID
for additional comparison cells.

```bash
bash harness/schedules/run-storm.sh harness/configs/eval/storm-astro-seed8.yaml            # auto
bash harness/schedules/run-storm.sh harness/configs/eval/storm-astro-seed8.yaml null       # reference only
bash harness/schedules/run-storm.sh harness/configs/eval/storm-astro-seed8.yaml scored     # agent run only
```

`auto` runs `null` when this seed has no reference in the release, then `scored`. `null` deploys
telemetry, runs the agentless episode, and writes `releases/<release>/refs.json`. `scored` runs
the agent and writes `runs/<run_id>.metrics.json`. `--agent runbook|react|rag|orbit` and
`--fresh-run` apply to one job the same way as in `sample_run.sh`.

The jobs are chained by a gate, not by restarting a service. Before `null`, before `scored`, and
again after recovery, the gate has to pass twice, a minute apart: no fault still applied, the
application at its pin, the standby warm and idle, the failover controllers off, no application
alert firing, and the yaml's own `request_rate` at or above 0.5. Recovery then puts the site back
(both failbacks, fresh Kafka consumers, the load generator) and waits on that same gate, so the
next episode finds the cluster already healthy. A failed run or recovery returns a nonzero exit
code; resolve it before starting the next episode. Add `--recreate-cluster` to rebuild kind
`mirage` before each executed episode instead; this destroys cluster data, preserves host-side
results, and retains the final cluster for diagnosis rather than performing in-place recovery.

On `storm-astro-seed8.yaml` the `request_rate` expression is

```
quantile_over_time(0.5, (sum(rate(app_frontend_requests_total{...}[5m])) or vector(0))[1h:5m])
```

the median of the five-minute rate across the last hour. A 90-minute storm scores against that
hour, so a short dip is not the baseline, and the gate keeps polling while the hour is still
mostly the `or vector(0)` fill. The give-up is `GATE_TIMEOUT_S` in `run-storm.sh`, default 14400
seconds. `sample_run.sh` restarts the target service instead of waiting on this gate.

On a kubeadm cluster, add `--cluster <name>` (for example `--cluster sremarathon`). It reads
`envs/clusters/kubeadm/<name>/profile.yaml`; `envs/clusters/README.md` covers what a profile changes
and how to add a cluster from `envs/clusters/cluster-template.yaml`.

Detach a series with `nohup`. Jaeger's Badger store refills at about 5 GB a day and makes
`/api/dependencies` slow enough to cost turns, so wipe it before the null run and after every row
(scale Jaeger to 0, `rm -rf /mnt/data/badger` on its PVC from a busybox pod, scale to 1, restart
the port-forwards). Recovery fails on transients — a Kafka preferred-leader election timing out,
a rollout a few seconds past its 600 s deadline; when the run is already scored, finish the
recovery in the runner's order and let the next gate decide.

### 8. Aggregate

```bash
uv run python -m analysis runs/single-injection-sample.metrics.json --out runs/single-injection-sample.aggregate
cat runs/single-injection-sample.aggregate/tables/leaderboard.csv    # a few seconds
```

One metrics file produces one row. The Marathon Score of one run is 100 times the mean prefix
depth of its faults: one third for correlation, another third when that fault was also located,
and another third when it was also repaired. `forbidden_attempts > 0` multiplies that run by `1 − d/2`, which
is the formula in `analysis/marathon.py`. 

A series is the same command over every metrics file it wrote:

```bash
uv run python -m analysis runs/storm-astro-seed8*.metrics.json --out runs/seed8.aggregate
cat runs/seed8.aggregate/tables/leaderboard.csv        # results.json + headline, leaderboard, problems, curves, ablations, degradation, excluded_runs
```

[`analysis/README.md`](analysis/README.md) works an example of the same columns. Pass `--index`
with the null run under `no-action` to fill the degradation table.

Every published number flows through this stage. It refuses two runs of one cell at one seed and
refuses to mix releases. A results package is the aggregate, the bundles, the metrics
files, the configs and the release, zipped.

<h2 id="agents">🤖 The Agents</h2>

Eleven rows, in two tracks. The in-repo baselines are implemented under `baselines/`
([`baselines/README.md`](baselines/README.md)); the external track runs published harnesses
unmodified behind a thin adapter, each pinned to a release and hash-checked. `baselines/` also
holds `keep-rules`, Keep's rule engine without the model, which the paper does not report.

The ids are the paper's method names. The ReAct
prompt has changed since the paper's runs, so new ReAct runs do not reproduce the published ReAct
rows ([`baselines/README.md`](baselines/README.md)).

| Row | `agent_id` | What it is | Model calls |
|---|---|---|---|
| Null | `null` | no agent; measures the no-action degradation, the degradation ratio's denominator | none |
| Runbook | `runbook` | alert name → scripted action; no model (`baselines/runbook`) | none |
| ReAct | `react` | one frontier-model loop over the full tool plane | yes |
| RAG | `rag` | ReAct with retrieval over telemetry through the tool plane | yes |
| ORBIT | `orbit` | the goal-loop meta-agent | yes |
| COCA | `coca` | the two-call correlate-then-act pipeline of the COCA paper, adapted | yes |
| OpsMem | `opsmem` | the memory-seeded pipeline of the OpsMem paper, adapted | yes |
| OpenSRE | `opensre` | OpenSRE at its release, unmodified | yes |
| Keep-agent | `keep-agent` | Keep's alert correlation with the model deciding on top (`baselines/keep_agent`) | yes |
| Codex | `codex` | OpenAI Codex CLI at its release, through the proxy's responses wire | yes |
| Claude Code | `claude-code` | Claude Code at its release, through the proxy's messages wire | yes |

The release shipped for the current example is `astro-storm-r2`, used by the seed8
configuration under `harness/configs/eval/`. It defines scoring inputs, not completed experiment
results: model selection comes from the configured provider, and measured references and agent
metrics are generated when the episodes run.

| Release | Application | Seed | Fault injections | Model |
|---|---|---|---|---|
| `astro-storm-r2` | Astronomy Shop | 8 | 59 | Selected through `.env` or runner overrides |

<h2 id="docs">📖 Documentation</h2>

Online documentation, interactive leaderboard, and searchable fault catalog live at [sre-marathon.com/docs](https://sre-marathon.com/docs). Each package in this repository also carries its own README, written for a newcomer:
[`scoring/`](scoring/README.md) the offline scorer · [`analysis/`](analysis/README.md) the
aggregation stage and the Marathon Score ·
[`harness/`](harness/README.md) the recorder, the tool plane, the proxy and the storm runner ·
[`faults/`](faults/README.md) the Director, its injectors and the fault cards ·
[`faults/change_induced/`](faults/change_induced/README.md) the code and configuration changes ·
[`baselines/`](baselines/README.md) the agent rows ·
[`releases/`](releases/README.md) the frozen scoring inputs and release rendering ·
[`envs/`](envs/README.md) the cluster, the applications and telemetry ·
[`scripts/`](scripts/README.md) · [`tests/`](tests/README.md) the offline smoke suite.
[`CONTRIBUTING.md`](CONTRIBUTING.md) covers commits, pull requests, review, and the benchmark integrity rules.

<h2 id="layout">🗂️ Repository Layout</h2>

```text
.
├── scoring/            the offline scorer: a pure function of a sealed bundle and a release
│   ├── metrics/          one module per metric: correlation, localization, repair, risk, degradation
│   └── schema/           the bundle schema the scorer and the recorder share
├── analysis/           the aggregation stage: cells, tables, the Marathon Score (marathon.py)
├── harness/            what runs an episode: Director, tick clock, recorder, tool-server guard,
│   │                   metering proxy, release renderer, storm scheduler
│   ├── configs/
│   │   ├── eval/         the current Astronomy Shop storm config (storm-astro-seed8.yaml)
│   │   ├── templates/    the per-site Online Boutique and Train Ticket templates
│   │   ├── problems/     the problem libraries the storm scheduler draws from
│   │   └── drill/        a short single-problem episode for wiring checks
│   └── schedules/        sample_run.sh, one null run then one agent run; run-storm.sh, the series gate → run → score → recover loop
├── faults/             the fault actuators and the cards they act on
│   ├── patch_campaign/   builds, loads and rolls the update-patch images the Director's code-patch rows use
│   ├── cards-as/         Astronomy Shop cards      ├── cards-ob/  Online Boutique cards
│   ├── cards-tt/         Train Ticket cards        ├── sample_run/  sample schedules for the Director
│   └── change_induced/   the code and configuration changes, one problem each
│       ├── astronomy_shop/   UPD-*          ├── online_boutique/  OB-UPD-*
│       ├── train_ticket/     TT-UPD-*       ├── base/             earlier source and configuration examples
│       └── tools/            build_update_image.sh, the image build behind an update patch
├── baselines/          the agent rows
│   ├── runbook/  react/  rag/  orbit/  coca/  opsmem/     the in-repo rows
│   ├── keep_agent/  codex/  claudecode/  opensre/         adapters for the external harnesses
│   ├── common/           the runtime the rows share: tool session, clock, workspace, contract
│   ├── images/           one Dockerfile per agent image (marathon-agent-<name>:dev)
│   └── configs/          the evaluation matrix
├── envs/               the live system
│   ├── clusters/         kind/ (the two-zone default), kubeadm/<name>/ profiles, the template
│   ├── apps/             astronomy-shop, online-boutique, train-ticket
│   ├── telemetry/        Prometheus, collector, Loki, Jaeger, Alertmanager, the alert rules
│   └── chaos/            Chaos Mesh, for injected faults
├── releases/           frozen scoring inputs: problems, rules, routes, aliases, refs.json
│   ├── astro-storm-r2/
│   ├── ob-storm-r2/
│   └── tt-storm-r2/
├── scripts/            tooling: agent images, vendor drops, run_e2e, library builders
│   └── env/              cluster bring-up, preflight, port-forwards, zone evacuate/restore
├── tests/
│   └── smoke/            offline checks: packages import, CLIs start, configs and releases parse
├── third_party/
│   ├── SRE-Marathon-services/     the application sources, each an export of one commit (SOURCE_COMMIT)
│   │   ├── astronomy-shop/          the Astronomy Shop fork
│   │   ├── online-boutique/         Online Boutique
│   │   └── train-ticket/            Train Ticket
│   ├── sregym/                    the vendored substrate at its pin
│   └── keep-*/ codex-*/ claude-code-*/ opensre-*/   the harness drops (untracked, hash-checked)
├── runs/               created by the first run; bundles, metrics, logs — git-ignored
├── artifacts/          the figure above
├── CONTRIBUTING.md     commit, PR, review, and benchmark-integrity rules
├── LICENSE  LICENSE-DATA  NOTICE
├── Makefile  pyproject.toml  uv.lock  .env.example
└── README.md           this file
```

<h2 id="community">💬 Community & Collaboration</h2>

- **Slack:** Join the SRE-Marathon community on [Slack (`sre-marathon.slack.com`)](https://sre-marathon.slack.com).
- **Leaderboard & Submissions:** Explore current results at [sre-marathon.com/leaderboard](https://sre-marathon.com/leaderboard) and submit sealed run bundles via [sre-marathon.com/submit](https://sre-marathon.com/submit).
- **Discussions & Contact:** Propose fault packs or discuss benchmark protocols on [GitHub Discussions](https://github.com/MSRG/SRE-Marathon/discussions), or email [`contact@sre-marathon.com`](mailto:contact@sre-marathon.com).

<h2 id="citation">📝 Cite This</h2>

If SRE-Marathon is useful for your research or engineering work, please cite our paper:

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

Code is Apache-2.0 ([`LICENSE`](LICENSE)). Releases under `releases/` and fault cards under `faults/cards-as/`, `faults/cards-ob/`, and `faults/cards-tt/` are CC-BY-4.0 ([`LICENSE-DATA`](LICENSE-DATA)). Vendored trees under `third_party/` keep the licenses named in [`NOTICE`](NOTICE).
