# Benchmark agents

The benchmark includes locally implemented baselines and external agents. Adapters run external agents at pinned release versions without modifying upstream code. The supported `agent_id` values are `runbook`, `react`, `rag`, `orbit`, `coca`, `opsmem`, `opensre`, `keep-agent`, `keep-rules`, `codex`, and `claude-code`. The [project README](../README.md#agents) describes the evaluated methods.

The harness starts a separate process for each agent invocation. At each tick, the agent receives service URLs and a workspace directory. The harness withholds provider credentials, the episode configuration, and the ground-truth ledger.

| Directory | Description |
|---|---|
| `common/` | Shared clients, workspace controls, durable storage, and required outputs. External adapters also share settings and limits (`xtrack.py`), mapping checks, handoff parsing, rules, invocation messages, persistent state, turn management, and a stdio MCP adapter. |
| `runbook/` | **Runbook** groups alerts by object, publishes a predefined root cause for each incident, and selects a scripted repair by alert name. It provides a baseline with no model cost. |
| `react/` | **ReAct** uses a single model loop with tool access, no subagents, and no memory. The revised prompt reflects that only the committed diagnosis is scored. Current runs do not reproduce the published ReAct results. |
| `rag/` | **RAG** ranks telemetry associated with alerts and makes one structured decision per tick. |
| `orbit/` | **ORBIT** coordinates goal-driven tasks through MCP with the same tool access controls. |
| `keep_agent/` | **Keep** correlates alerts with CEL rules and dispatches repairs through workflows. `keep-rules` uses no model. `keep-agent` adds one retrieval-based inference per tick. Both use `marathon-agent-keep` for Pydantic v1 compatibility. See the [Keep guide](keep_agent/README.md). |
| `opensre/` | **OpenSRE** runs Tracer Cloud’s unmodified agent through its public interfaces. The adapter restricts MCP tools to the benchmark set, proxies model calls, converts handoffs into claims, and defers repairs until the mapping is published. Only `runtime.py` imports OpenSRE inside `marathon-agent-opensre`. |
| `coca/` | **COCA** maps logs to source statements, reconstructs execution paths to depth 2, and makes two model calls per diagnosis. This adaptation uses `lifecycle.py`, the standard library, and only `code_search` and `read_file` for source access. |
| `opsmem/` | **OpsMem** matches a short-term incident graph against a long-term library of failure patterns. The adaptation retains the original prompts and runs with `lifecycle.py` in `marathon-agent-opsmem`. |
| `codex/` | **Codex** uses the pinned OpenAI CLI binary. The adapter writes `config.toml` and `AGENTS.md`, configures the proxy’s Responses API and `common/mcp_shim.py` as the sole MCP server, and disables shell access, web search, and retries. Each tick it runs `codex exec --json`, enforces turn limits from events, parses the handoff, and publishes required claims. |
| `claudecode/` | **Claude Code** runs Anthropic’s unmodified CLI headlessly once per tick in `marathon-agent-claudecode`. The adapter restricts MCP access to `common/mcp_shim.py`, translates streaming requests for the proxy (`wire.py`, `shim.py`), and converts handoffs into claims via `common/turn.py`. Tests substitute a mock binary. |
| `lifecycle.py` | Shared incident management for COCA and OpsMem. It publishes Runbook’s alert groups, selects repairs for diagnosed incidents with one retrieval-based call per tick, and resolves incidents after two consecutive ticks without alerts. Each method supplies its own diagnosis. |
| `images/` | Dockerfiles and pinned dependencies. `python3 scripts/agent_images.py --list` lists available images (`marathon-agent-<name>:dev`). `scripts/agent_images.py <name>` builds one image. |
| `configs/` | Evaluation matrices (`matrix*.yaml`) and the campaign index identifying the baseline model. `scripts/run_matrix.py` runs one episode per agent, backend, and seed combination. |

## Agent environment variables

| Variable | Description |
|---|---|
| `MARATHON_TOOL_URL` | Tool server. `GET /tools` lists available tools and `POST /tool/<name>` invokes one. |
| `MARATHON_MCP_URL` | MCP access to the same tools and permissions for ORBIT and external adapters. |
| `MARATHON_PROXY_URL` | Model proxy supporting `POST /v1/chat/completions`, `POST /v1/messages`, and `POST /v1/responses`. The proxy selects the model. |
| `MARATHON_WORKSPACE` | Persistent, harness-managed directory and the agent’s only writable path. Workspace contents are excluded from scoring. |

`common/workspace.py` requires an existing workspace, confines resolved paths to it, and supports atomic JSON replacement and durable JSON Lines appends. ReAct uses it for checkpoints. ORBIT stores its state, action ledger, event stream, and memory for recovery.

## Telemetry retrieval

`rag/telemetry.py` retrieves logs and traces for services named in alerts, along with the call graph. `gather` uses only `get_topology`, `query_logs`, `query_traces`, and `kubectl_list`. `TELEMETRY_TOOLS` documents this set and `test_rag_telemetry.py` verifies it. The harness independently blocks access to fault controls, the problem library, the ledger, and scoring data.

RAG ranks snippets with BM25 to avoid an additional unmetered model. Retrieval replaces exploratory tool calls, so RAG makes one inference per tick (`rag/plan.py` and `rag/__main__.py`).

OpsMem requires embedding similarity for memory retrieval. As disclosed in the paper, `opsmem/embedding.py` runs `BAAI/bge-small-en-v1.5` offline through ONNX Runtime in `marathon-agent-opsmem`. This is the only module that imports the embedding dependencies, and its inference is unmetered. `scripts/build_opsmem_seed.py` builds `opsmem/seed/` exclusively from a fixed list of public pages.

## Required agent outputs

`common/contract.py` requires every invocation to publish the current alert-to-incident mapping and a status for each open incident, even if the agent exhausts its budget.

All agents use `floor_claims` to format and order these outputs. The mapping comes first because the scorer evaluates repairs against the mapping in effect at the time of each action.

ReAct publishes open incident statuses over HTTP. ORBIT publishes a status and an uncommitted root-cause claim over MCP for every incident it tracks.

## Run an agent

Each agent uses the shared storm configuration with its own `agent_id` and `agent` block. `scripts/run_matrix.py` sets both for each combination in `configs/matrix.yaml`. Use `harness/schedules/run-storm.sh --agent` for supported local baselines. All runs, including simulations, require the episode’s release. Generate `astro-storm-r5` first as described in step 6 of the project README.

```bash
# List all configurations in the evaluation matrix without running them.
uv run python scripts/run_matrix.py --list

# Run one agent with one provider. The Bedrock Converse integration supports text only.
# For tool calls, select another provider from harness/providers.py.
uv run python scripts/run_matrix.py --agent react --provider anthropic --out runs/

# Test the same configuration offline without a cluster or credentials.
# Build the agent image first with scripts/agent_images.py.
uv run python scripts/run_matrix.py --agent react --provider anthropic --dry-run --out runs/
```
