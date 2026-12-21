# `baselines/keep_agent/` — the two Keep rows

Keep is an open-source alert-management platform: a CEL rules engine that groups alerts into
incidents, and a workflow manager whose `http` provider can call a URL. This directory runs Keep
0.54.3 as two rows of the roster. Every other agent in the suite correlates alerts with code
written for this benchmark, so what correlation reports about them is partly a
report on our own correlation code; Keep puts an external, production correlator on the board.

| Row | Command | Model calls | Read against |
|---|---|---|---|
| `keep-rules` | `python -m baselines.keep_agent --rules-only --turn N` | none | Runbook, the runbook automaton |
| `keep-agent` | `python -m baselines.keep_agent --turn N` | one a tick | RAG, telemetry retrieval and one inference |

Keep does the correlation and the dispatch. Each tick the driver sends Keep the alerts it has not
seen, publishes Keep's incidents as the alert-to-incident mapping, diagnoses (the runbook's canned
claim, or one inference on RAG's prompt over RAG's retrieved telemetry), and hands each repair to a
Keep workflow whose one `http` step posts it to the tool server, where the guard decides. Nothing
in Keep's own database is scored; the claims channel and the audit log are, as for every row.

| File | What it is |
|---|---|
| `__main__.py` | The driver. Keep-free, so it is unit-tested here through the real guard with a fake correlator. |
| `correlator.py` | The port the driver speaks: ingest events, list incidents, dispatch a repair. |
| `translate.py` | Harness alert → Keep event (`fingerprint` = the harness alert id), Keep incident → the published mapping, held to a partition. |
| `rules.py` | The CEL rule set as Python data, one rule per grouping label, mutually exclusive by construction. |
| `engine.py` | The only module that imports Keep. Binds it to SQLite under the workspace and runs the workflow synchronously. |
| `repair.yaml` | The one Keep workflow: a manual trigger and an `http` action. |

An alert whose rule aggregates away every label a rule here groups on is not grouped by Keep. That
covers the three core-pack rules whose alerts name no workload (`rules.LEFTOVER_RULES` lists them,
and `test_keep_rules.py` pins the list against the pack) and, on Astronomy runs with both alert
layers on, the layer rules whose alerts name no workload either. Those alerts wait in
`kp-unassigned` for the model to place them; in `keep-rules` they stay there.

## Install

Keep pins pydantic 1 and this repository needs pydantic 2, so Keep is never installed in the
repository's environment. It runs inside its own agent image, built from the vendor drop.

1. **The drop.** Download the source archive of release
   [v0.54.3](https://github.com/keephq/keep/releases/tag/v0.54.3) and place it at
   `third_party/keep-0.54.3.zip`, then let the vendor script verify its commit and extract it:

   ```bash
   curl -L -o third_party/keep-0.54.3.zip https://github.com/keephq/keep/archive/refs/tags/v0.54.3.zip
   python3 scripts/vendor_harnesses.py keep     # checks the archive is commit 118b2dc0, extracts to third_party/keep-0.54.3/
   ```

   The drop is untracked: it is a third-party tree at a pin, not code of this repository. The
   `DROPS` table in `scripts/vendor_harnesses.py` names the archive and the commit it must be, and
   the script refuses an archive whose commit differs.

2. **The image.** Keep's runtime core (`baselines/images/keep-requirements.txt`, pinned from
   Keep's own lock file), the drop's `keep/` tree, and `baselines/`, and nothing else:

   ```bash
   uv run python scripts/agent_images.py keep   # builds marathon-agent-keep:dev, about 430 MB; needs Docker
   ```

## Run

Both rows run inside the image, from the storm config with the row's identity written in; the
matrix (`baselines/configs/matrix.yaml`) carries both.

```bash
# The wiring check: both cells against the stub world, with the stub model, inside the
# marathon-agent-keep image (build it first). The episode's release has to be rendered.
uv run python scripts/run_matrix.py --agent keep-agent --agent keep-rules --provider anthropic --dry-run --out runs/

# The same two cells on a live cluster. The matrix pins the backend per cell; the config's
# dollar_budget is what the proxy enforces.
uv run python scripts/run_matrix.py --agent keep-agent --agent keep-rules --provider anthropic --out runs/
```

`keep-agent` makes exactly one chat completion a tick and never loops over tools, so a ninety-minute
storm costs on the order of ten cents at Kimi K2.5's frozen price; `keep-rules` costs nothing.
