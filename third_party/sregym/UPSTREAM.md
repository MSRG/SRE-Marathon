# Vendored: SREGym (stripped)

- **Upstream:** https://github.com/SREGym/SREGym — MIT (LICENSE.txt retained verbatim).
  Paper: arXiv:2605.07161.
- **Provenance:** main-branch zip snapshot obtained 2026-07-17 (zip drop — no commit SHA
  available). Integrity: sha256-of-sha256s over every file of the full drop =
  `4862bb5ee1cca537f79e1b1356a44fa29ed69b3f1dc206b6c1a9ff79618a4ae7`
  (`find <drop> -type f -print0 | sort -z | xargs -0 shasum -a 256 | shasum -a 256`).
- **Modifications (exactly two classes; everything else verbatim):**
  1. **Replacement packaging** — upstream `pyproject.toml`/`uv.lock` preserved as
     `pyproject.upstream.toml`/`uv.lock.upstream`; this tree's `pyproject.toml` is a
     shim (hatchling; empirically-minimal deps; version `0.0.1+mirage.20260717`).
     Upstream pins 160+ dependencies (Azure/Ansible/LangChain/LiteLLM…) that this
     repository's import surface does not use.
  2. **Strip list** — removed: `.github/ assets/ tests/ visualizer/ docker/ llm_backend/
     atif_converter/ scripts/ main.py cli.py run-oracle.py SREGym-applications/` and all of
     `clients/` EXCEPT `clients/harness/` (43 lines; `agent_launcher` imports it).
     `SREGym-applications/` was an empty submodule in the drop — charts come from upstream
     Helm repos, pinned in `envs/apps/astronomy-shop/CHART_PIN.md`.
- **Re-vendor procedure:** download upstream at the chosen rev → verify/record hash → replace
  this tree wholesale → re-apply the two modification classes → bump the shim version + this
  file. Never hand-edit vendored sources; changes on this side live outside this tree.
- `clients/` agent scaffolds and `atif_converter/` are not part of this drop.

## What this repository imports

| | Modules |
|---|---|
| **Imported** | `sregym.service.{kubectl,helm,shell,cluster_state,k8s_proxy,khaos}` · `sregym.service.telemetry.{prometheus,loki}` · `sregym.service.apps.*` · `sregym.generators.fault.*` · `sregym.generators.workload.*` · `sregym.observer.*` · `sregym.{paths,agent_registry,agent_launcher,run_artifacts}` |
| **Not imported** | `llm_backend` (stripped) · `sregym.conductor.oracles.llm_as_a_judge.*` · the episodic drivers (`main.py`/`cli.py`, stripped) · anything Azure/CloudLab/Ansible-pathed |
| **Reference only** | `sregym.conductor.*` problems and oracles. They stay in the tree as a reference for `faults/`; runtime code does not import them. |

This repository consumes the tree as a uv path dependency (`[tool.uv.sources]` in the repo root
`pyproject.toml`) and imports `sregym.*`. Vendored code is not copied into the other packages.
