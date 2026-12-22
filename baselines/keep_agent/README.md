# Keep baselines

Keep 0.54.3 provides an external implementation of alert correlation for comparison with the benchmark’s own algorithms. Its CEL rules group alerts into incidents, and its workflow engine dispatches repairs through the `http` provider.

| Agent ID | Command | Model calls | Comparison baseline |
|---|---|---|---|
| `keep-rules` | `python -m baselines.keep_agent --rules-only --turn N` | None | Runbook |
| `keep-agent` | `python -m baselines.keep_agent --turn N` | One per tick | RAG |

At each tick, the driver sends new alerts to Keep and publishes the resulting incident mapping. It diagnoses incidents using a predefined Runbook claim or one model call with RAG’s prompt and retrieved telemetry. A Keep workflow submits each repair to the tool server for authorization. Scoring uses published claims and the audit log, excluding Keep’s internal database.

| File | Purpose |
|---|---|
| `__main__.py` | Driver tested with the actual access controls and a mock correlator, without importing Keep. |
| `correlator.py` | Interface for ingesting events, listing incidents, and dispatching repairs. |
| `translate.py` | Converts harness alerts to Keep events using the alert ID as `fingerprint`. Converts incidents to a mapping that partitions the alerts. |
| `rules.py` | Mutually exclusive CEL rules defined in Python, one per grouping label. |
| `engine.py` | The only module that imports Keep. Uses SQLite in the workspace and executes workflows synchronously. |
| `repair.yaml` | Manually triggered Keep workflow with one `http` action. |

Keep cannot group alerts that lack all grouping labels. These include three core rules listed in `rules.LEFTOVER_RULES` and verified by `test_keep_rules.py`, plus alerts without workload labels from the two optional Astronomy Shop layers. `keep-agent` keeps these alerts in `kp-unassigned` until the model assigns them. Under `keep-rules` they remain there.

## Install

Keep requires Pydantic 1, while the repository uses Pydantic 2. Install Keep only in its dedicated agent image.

1. Download the [v0.54.3 source archive](https://github.com/keephq/keep/releases/tag/v0.54.3) to `third_party/keep-0.54.3.zip`, then verify and extract it.

   ```bash
   curl -L -o third_party/keep-0.54.3.zip https://github.com/keephq/keep/archive/refs/tags/v0.54.3.zip
   python3 scripts/vendor_harnesses.py keep     # checks the archive is commit 118b2dc0, extracts to third_party/keep-0.54.3/
   ```

   The extracted source is untracked. `scripts/vendor_harnesses.py` checks the archive against the commit in `DROPS` and rejects mismatches.

2. Build the image from the extracted `keep/` directory, `baselines/`, and the runtime dependencies in `baselines/images/keep-requirements.txt` pinned from Keep’s lock file.

   ```bash
   uv run python scripts/agent_images.py keep   # builds marathon-agent-keep:dev, about 430 MB; needs Docker
   ```

## Run

Both agents use the same image and storm configuration with distinct agent IDs in `baselines/configs/matrix.yaml`.

```bash
# Test both variants in a simulated environment with a stub model.
# Build marathon-agent-keep and generate the release before running the test.
uv run python scripts/run_matrix.py --agent keep-agent --agent keep-rules --provider anthropic --dry-run --out runs/

# Run both variants on a live cluster with the backend specified in the matrix.
# The proxy enforces the configured dollar_budget.
uv run python scripts/run_matrix.py --agent keep-agent --agent keep-rules --provider anthropic --out runs/
```

`keep-agent` makes one chat completion per tick without repeated tool calls. At the fixed Kimi K2.5 price, a 90-minute run costs approximately $0.10. `keep-rules` incurs no model charges.
