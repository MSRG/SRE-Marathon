# Benchmark releases

Release directories provide fixed scoring inputs for recorded run bundles. This repository keeps
[`astro-storm-r4`](astro-storm-r4/README.md), the Astronomy Shop storm benchmark.

| File | Purpose |
|---|---|
| `release.json` | Release ID, application and rule-pack versions, sampling interval, objectives, and action limits. |
| `problems/*.json` | Per-problem predicates used to check whether the faulty artifact was repaired. |
| `refs.json` | User-impact references by seed: measured agentless impact (`null`) and perfect-repair impact (`oracle`). |
| `rules.json` | Generated alert rule names checked against Prometheus before a run. |
| `routes.json` | Optional request-path-to-service mapping for alert attribution. |
| `aliases.json` | Equivalent artifact and category names accepted during diagnosis scoring; copied automatically from the fixed template. |
| `README.md` | Release scope and measurement conditions. |

Generate release data with `python -m harness.render_release` using an episode configuration and
fault library. Add measured references with `--refs-from <agentless-bundle>`. Route mappings are
supplied through `--routes`. Rendering automatically copies the alias table for the episode's
application from `harness/configs/aliases/`, using a repository-relative template path resolved
from the generator, independent of the working directory. The template is maintained separately;
release notes remain separately authored.

Rendering validates the alias template before writing any release files. Both alias arrays must contain nonempty string pairs. Equivalent existing tables are preserved; conflicting or invalid tables are rejected, even with --force. This applies automatically, including with --refs-from.


A release is frozen once used for scoring. Changes to scoring inputs require a new release ID,
which must match the ID recorded in the run bundle. Agent-added `agent/*` alerts are excluded
from correlation scoring.

`astro-storm-r4` pins a 15-second sampling interval. Gaps wider than two intervals raise
`series_gap`. Only seed 7 has a measured reference; other seeds have no normalized user-impact
score.
