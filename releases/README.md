# Benchmark releases

Each release directory contains fixed scoring inputs for recorded runs. [`astro-storm-r4`](astro-storm-r4/README.md) defines the Astronomy Shop storm benchmark.

| File | Purpose |
|---|---|
| `release.json` | Release ID, application and rule-pack versions, sampling interval, objectives, and action limits. |
| `problems/*.json` | Per-problem predicates used to check whether the faulty artifact was repaired. |
| `refs.json` | User-impact references by seed: measured agentless impact (`null`) and perfect-repair impact (`oracle`). |
| `rules.json` | Generated alert rule names checked against Prometheus before a run. |
| `routes.json` | Optional request-path-to-service mapping for alert attribution. |
| `aliases.json` | Equivalent artifact and category names accepted during diagnosis scoring; copied automatically from the fixed template. |
| `README.md` | Release scope and measurement conditions. |

Generate a release from an episode configuration and fault library with `python -m harness.render_release`. Use `--refs-from <agentless-bundle>` for measured references and `--routes` for route mappings. The generator copies the application’s alias table from `harness/configs/aliases/` using a path relative to the repository, independent of the working directory. Maintain the template and release notes separately.

Before writing any files, the generator checks that both alias arrays contain pairs of nonempty strings. It preserves equivalent tables and rejects invalid or conflicting ones, even with `--force` or `--refs-from`.

After scoring, any change to the scoring inputs requires a new release ID. The ID must match the one recorded in the run bundle. Correlation scoring excludes alerts added by agents (`agent/*`).

`astro-storm-r4` samples every 15 seconds. Gaps longer than two intervals trigger `series_gap`. Only seed 7 has a measured reference and can receive a normalized user-impact score.
