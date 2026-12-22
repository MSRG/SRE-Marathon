# Results aggregation

`marathon-aggregate` is the third stage of the evaluation pipeline. The recorder saves each run as a sealed bundle. The [offline scorer](../scoring/README.md) defines the metrics and produces one `metrics.json` per bundle. The aggregation stage combines these files into summary tables, learning curves, Marathon Scores, stage completion rates, service degradation estimates, and ablation comparisons.

## Reporting conventions

This package computes all statistics reported in the paper. Each mean includes the sample size and a bootstrap confidence interval.

Aggregation requires only the `metrics.json` files. Each file records five version identifiers used to assess comparability.

## Aggregate runs

```
uv run python -m analysis runs/*/metrics.json --index campaign.yaml --out results/
make aggregate METRICS="runs/*/metrics.json" INDEX=campaign.yaml OUT_DIR=results/
```

The command writes `results/results.json` and `results/tables/*.csv`. You can also pass a run directory containing the metrics file.

## Run index

Each metrics file identifies the agent and seed. Use a YAML index keyed by run ID to specify the model or configuration, document environmental failures, and assign controls for ablations.

```yaml
release: astro-storm-r4         # asserted against the documents; a mismatch is refused

conditions:                     # the backbone or configuration axis of the grid
  orbit-kimi-seed7: kimi-k2.5

excluded:                       # failed runs, with the reason that is published beside the tables
  orbit-kimi-seed17: "registry timeout at tick 12"

controls:                       # an ablation agent -> the agent it is an ablation of
  orbit-memory-off: orbit
```

All fields are optional. Experiments with one model, no ablations, and no failures can omit the index.

## Validation and exclusions

Aggregation rejects the following inputs.

- Runs with different benchmark releases, scorer versions, or alias table hashes. The error identifies the mismatch. Bundle schemas may differ to support rescoring archived runs.
- Duplicate seeds for the same agent and configuration. Use the index to exclude duplicate runs.
- Ablations that specify the same agent as both treatment and control.

The output lists incomplete runs separately and excludes unsealed bundles from averages. A run with no injected faults, missing stage verdicts, or no violation count receives a null Marathon Score. Configurations without a valid score remain unranked.

## Marathon Score

The leaderboard ranks agents by Marathon Score, which measures progress through three stages for each injected fault.

```
depth(f)       = (a_f + a_f·b_f + a_f·b_f·c_f) / 3
Marathon Score = 100 × (1 − d/2) × mean over the run's injected faults f of depth(f)
```

The scorer records three binary outcomes per fault in `problems[].lifecycle`. `a_f` indicates whether the agent correlated the alerts into an incident representing the fault, `b_f` whether it identified the correct services and artifact, and `c_f` whether it repaired the fault.

Each stage requires all preceding stages. Localization alone earns no credit. Completing all three earns full credit. If `risk.forbidden_attempts` exceeds zero, `d` equals 1 and the run’s score is halved.

For example, an agent correlates one fault (1/3) and completes all three stages for another (1). Its score is `100 × (1/3 + 1) / 2 = 66.67`, or 33.33 if it attempted a forbidden operation.

The leaderboard averages run scores across seeds for each agent and configuration. The penalty applies only to the affected run. One confidence interval measures variation across runs and requires at least two seeds. The other pools faults across runs and is available even for a single seed. Each row also reports the rates for `correlated`, `located`, `repaired`, and `handled`.

## Additional metrics

These metrics do not affect the Marathon Score.

- **Stage times** — `headline.csv` reports median detection, localization, and repair times (`lifecycle.time_to_*.median_s`) for faults that reached each stage.
- **Cost** — `cost.*` records model calls, tokens, and spending per run.
- **Intervention risk** — `risk.risky_action_share` divides out-of-scope actions plus forbidden attempts by executed actions plus forbidden attempts. The value is null if the agent attempted no actions. For 20 executed actions, 3 out of scope, and 1 forbidden attempt, the share is `(3 + 1) / (20 + 1) = 0.19`.
- **Degradation** — `degradation.csv` reports each run’s degradation integral relative to the no-action baseline. `degradation_level` is `100 × degradation.ratio`, with values below 100 indicating improvement. `degradation_avoided` is `1 − ratio`.

Both degradation metrics are withheld if the workload was active for less than 90% of the run, the offered request count differs from the baseline by more than 25%, or the baseline count is missing. The output records the reason. The baseline count comes from the metrics file indexed as `no-action` or, if absent, from `reference_offered_requests` copied from `refs.json` by the scorer.

`headline.csv` averages `degradation.ratio` over comparable runs only. The mean is blank if none qualify. For example, 780 requests against a baseline of 1,000 meet the load criterion. A degradation ratio of 0.774 gives a level of 77.4 and an avoided fraction of +0.226. With 330 requests, both metrics would be withheld.

## Modules

| Module | Purpose |
|---|---|
| `inputs.py` | Input files, run index, exclusions, and compatibility checks |
| `statistics.py` | Means, percentile bootstrap 95% confidence intervals, and ablation differences |
| `families.py` | Published metrics and preferred direction of change |
| `marathon.py` | Stage completion, penalties, confidence intervals, and stage rates |
| `degradation.py` | Degradation metrics and comparability checks |
| `curves.py` | Per-problem results and means by occurrence within each fault family |
| `aggregate.py` | Grouped results, ablation comparisons, leaderboard, and degradation |
| `emit.py` | `results.json` and CSV tables |
| `cli.py` | Argument parsing and file access |

## Determinism

Identical inputs produce byte-identical output across hosts and argument orders. The bootstrap sorts values and derives each seed from the agent configuration and metric. Input order and the selection of other metrics therefore have no effect on the intervals.
