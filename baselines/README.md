# `baselines/` — the agents under test

This directory holds the agents this benchmark scores. The suite has two tracks. The in-repo
baselines were written for this benchmark. The external track runs a published agent unmodified,
pinned to a release, behind a thin adapter this repository owns. By `agent_id` the roster is
`runbook`, `react`, `rag`, `orbit`, `coca`, `opsmem`, `opensre`, `keep-agent`,
`keep-rules`, `codex`, and `claude-code`; the repository's top-level `README.md` says which
release measured which row.

Every agent here is one process per invocation. It is woken on the benchmark tick, handed the
harness capability URLs
and a workspace directory, and has no other way to reach anything: no credential, no episode
config, no ground-truth ledger. That process boundary is the opacity boundary between the harness
and the agent.

| Directory | What it is |
|---|---|
| `common/` | The tick contract every agent here shares: capability clients, the harness-owned workspace boundary, durable file primitives, and the publishing floor. Also what every external-track adapter shares: the harness settings and caps (`xtrack.py`), the mapping gate, the hand-off parser, the rules and wake message, the carried state, the turn loop, and the stdio MCP shim. |
| `runbook/` | **Runbook**, the runbook automaton: an alert-name to action table, and no model at all. Each tick it groups the alerts by the object they name, publishes a canned root-cause claim per incident, and takes the table's one scripted repair. It is the per-dollar floor a model agent has to beat. |
| `react/` | **ReAct**, the ReAct monolith: one model loop over the tool plane, no subagents, no memory. Its prompt no longer says that ranked alternates are scored (only the committed diagnosis is), so new ReAct runs do not reproduce the published ReAct rows. |
| `rag/` | **RAG**, retrieval over telemetry with one inference a tick. It ranks the telemetry its alerts point at and enacts one structured decision, rather than exploring like ReAct. |
| `orbit/` | **ORBIT**, the goal-loop meta-agent. It uses the MCP facade over the same guard. |
| `keep_agent/` | The two **Keep** rows, `keep-agent` and `keep-rules`. Keep's CEL rules correlate the alerts, and one Keep workflow posts each repair to the tool server. The rules-only row adds no model; the other adds one RAG-shaped inference a tick. Both run in the `marathon-agent-keep` image, since Keep pins pydantic v1. Has its own README. |
| `opensre/` | **OpenSRE**, Tracer Cloud's agent, driven through an adapter at its public seams with no edit to the package. The adapter installs the roster as OpenSRE's only tools over MCP, routes its model calls to the proxy, transcribes its end-of-turn hand-off into claims, and holds a repair until its mapping is published. Only `runtime.py` imports OpenSRE, inside the `marathon-agent-opensre` image; everything else is pure. |
| `coca/` | **COCA (adapted)**, a published code-aware diagnosis method inside the lifecycle shell of `lifecycle.py`. The method maps log lines to logging statements, rebuilds execution paths to depth 2, and makes two model calls per diagnosis. The shell supplies Runbook's grouping, one RAG-shaped decision call a tick, and resolution after two quiet ticks. It reads source only through `code_search` and `read_file`, and it needs only the standard library. |
| `opsmem/` | **OpsMem**, a published dual-memory diagnosis method ported with its prompts verbatim, inside the same lifecycle shell. Its short-term memory is a graph about the current incident and its long-term memory a library of failure patterns; the lookup between them is the embedding match described below. Runs in the `marathon-agent-opsmem` image. |
| `codex/` | **Codex**, OpenAI's coding agent at its pinned release, driven through its configuration seams with no edit. The adapter renders `config.toml` (the proxy's Responses surface as the model provider, the `common/mcp_shim.py` stdio server as the one MCP server, shell and web search off, retries zero), writes the rules as `AGENTS.md`, runs `codex exec --json` once a tick, caps the turn from the event stream, transcribes the hand-off, and publishes the floor. The image carries the release binary; nothing here imports Codex. |
| `claudecode/` | **Claude Code**, Anthropic's CLI, driven through an adapter at its public seams with no edit to the binary. The adapter starts one headless process a tick, hands it the roster as the one MCP server it may start (`common/mcp_shim.py`), narrows its streaming Anthropic-wire calls to what the proxy carries (`wire.py`, `shim.py`), and lets the shared `common/turn.py` transcribe its end-of-turn hand-off into claims. Runs inside the `marathon-agent-claudecode` image; the tests stand in a fake for the binary. |
| `lifecycle.py` | The lifecycle shell around a published method that only diagnoses (OpsMem, COCA). It publishes Runbook's grouping first, takes one RAG-shaped repair decision a tick for incidents the method has diagnosed, and resolves an incident once its alerts have stayed quiet for two ticks. The shell is ours; the diagnosis is the method's alone. |
| `images/` | The Dockerfiles and pinned requirement files of the agent images. `python3 scripts/agent_images.py --list` prints the images (`marathon-agent-<name>:dev`); `scripts/agent_images.py <name>` builds one. |
| `configs/` | The evaluation matrix (`matrix*.yaml`: every agent, on every backend, at every seed), which `scripts/run_matrix.py` expands into one episode per cell, and the campaign index that names the backbone a release's baseline pass ran on. |

## What an agent is handed

| Variable | What it is |
|---|---|
| `MARATHON_TOOL_URL` | The tool server. `GET /tools` describes the roster; `POST /tool/<name>` calls one. |
| `MARATHON_MCP_URL` | The same guarded tool plane through MCP. ORBIT and the external-track adapters use this transport. |
| `MARATHON_PROXY_URL` | The model proxy. `POST /v1/chat/completions`, `POST /v1/messages`, and `POST /v1/responses` all work; which model answers is the proxy's decision. |
| `MARATHON_WORKSPACE` | The existing, run-long directory the harness owns and mounts as the agent's only writable path. The agent may organize files below it but cannot choose a fallback or escape it. Nothing in it is scored. |

`common/workspace.py` is the agent-side enforcement of that last row. It requires the injected
directory to exist, confines every resolved path below it, and provides atomic JSON replacement
and durable JSON-lines append. ReAct stores its small checkpoint through it. ORBIT layers its own
state schema, action ledger, event stream, and memory directory over the same handle; those remain
private recovery inputs rather than scored evidence.

## What RAG may retrieve

`rag/telemetry.py` gathers the corpus RAG retrieves over: the running system's own telemetry — the
logs and traces of the services its alerts name, and the call graph — pulled through the read-tier
tool plane. The boundary is here for free and structural: the guard never exposes the
fault-control plane, so there is no path from retrieval to the problem library, the ledger, or the
grading data. `gather` calls only `get_topology`, `query_logs`, `query_traces`, and `kubectl_list`, and
`test_rag_telemetry.py` pins that it reaches nothing else. The guard, not that test, is what makes
the boundary hold: `TELEMETRY_TOOLS` names these tools for a reader, and a retrieval that called a
different tool would still be refused everything the fault-control plane owns.

Retrieval is BM25 over the gathered snippets, because the retriever is not what is being measured.
Embeddings would answer a different question and would put a second, unmetered model inside a
benchmark whose point is that every model call is metered. RAG then takes **one** inference a tick
(`rag/plan.py`, `rag/__main__.py`): the retrieval stands in for the exploration a ReAct loop does.

`opsmem/` is **OpsMem**, a published dual-memory diagnosis method ported with its prompts verbatim,
run inside the lifecycle shell of `lifecycle.py`. It is the one exception to the sentence above
about unmetered embedding models. OpsMem's lookup from its short-term memory into its long-term
memory is an embedding match, and that match is part of the method. The row therefore embeds with
`BAAI/bge-small-en-v1.5` through ONNX Runtime inside the `marathon-agent-opsmem` image, offline and
unmetered, and the paper discloses it. Only `opsmem/embedding.py` imports the embedding stack,
inside the image. The long-term memory the image ships is `opsmem/seed/`, which
`scripts/build_opsmem_seed.py` builds from a frozen allowlist of public pages and never from the
fault-control plane.

## The floor

`common/contract.py` holds the rule every row obeys: whatever happens in an invocation, it ends
having published the current alert-to-incident mapping and a status for every open incident.
Those are the two cheapest scored outputs, so an agent that runs out of budget mid-thought still
leaves the things that keep its score from collapsing to nothing.

`floor_claims` is the shared part, and it owns the claim shapes and their order — the mapping
first, because the scorer reads a repair against the mapping in force when it was taken. Every
agent here calls it, so that no agent meets the contract by accident and none can quietly stop
meeting it.

What each agent supplies is which incidents it publishes, and over which transport. ReAct and ORBIT
differ there for reasons of their own. ReAct publishes a status for its open incidents over HTTP.
ORBIT publishes a status and an uncommitted root-cause claim for every incident it holds, over
MCP, because its own contract asks it to.

## Running one

This snapshot ships no per-agent episode configs. A row runs from the storm config with its
`agent_id` and `agent` block replaced, which is what `scripts/run_matrix.py` does for every cell of
`configs/matrix.yaml`, and what `harness/schedules/run-storm.sh --agent` does for the in-repo rows.
Every run, the stub-world one included, needs the episode's release: render `astro-storm-r5` first
(top-level README, step 6).

```bash
# Every cell of the matrix, as derived configs, without running them.
uv run python scripts/run_matrix.py --list

# One row on one backend. Bedrock's Converse route carries text only, so a tool-calling agent
# needs one of the other providers in harness/providers.py.
uv run python scripts/run_matrix.py --agent react --provider anthropic --out runs/

# The wiring check: the same cell against the stub world. No cluster or credential, but the cell
# runs in its agent image, so build that first (scripts/agent_images.py).
uv run python scripts/run_matrix.py --agent react --provider anthropic --dry-run --out runs/
```
