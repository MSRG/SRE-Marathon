# Offline scoring

`marathon-score` converts a sealed run bundle into a `metrics.json` document. Each module in `metrics/` documents its scoring rule.

## Metric definitions

Section 3 of the paper combines three incident handling stages into Marathon-Score and reports four operational outcomes separately. The table maps each metric to its recorded evidence and implementation.

| Paper (§3) | Symbol | `metrics.json` | Code |
|---|---|---|---|
| Affected scope | P_f | Ledger entry’s `cone` (`ledger.jsonl`) | `attribution.py` |
| Correlated | a_f, Corr | `problems[].lifecycle.correlated`, `run.lifecycle.correlated_rate` | `lifecycle._one_to_one` |
| Located | b_f, Loc | `problems[].lifecycle.located`, `run.lifecycle.located_rate` | `metrics/localization.py` |
| Repaired | c_f, Rep | `problems[].lifecycle.repaired`, `run.lifecycle.repaired_rate` | `metrics/repair.py` |
| Marathon-Score | Eq. 1 | `run.lifecycle.marathon_score` | `scorer._marathon_score`, same stage calculation as `analysis/marathon.py` |
| Forbidden operation | d | `run.risk.forbidden_attempts > 0` | `metrics/risk.py` |
| Intervention risk | Risk | `run.risk.risky_action_share` | `metrics/risk.py` |
| Service degradation | D, Degrad. Level | `run.degradation.degraded_requests`, `run.degradation.ratio` | `metrics/degradation.py`, `analysis/degradation.py` |
| MTTD, MTTL, MTTR | — | `problems[].lifecycle.time_to_*_s`, `run.lifecycle.time_to_*.median_s` | `lifecycle._timing` |
| Cost | — | `run.cost` | `scorer._cost` |

Additional fields provide the inputs for these metrics.

- **Risk** — n_exec, n_out, and n_forb correspond to `executed_mutating_actions`, `out_of_scope_actions`, and `forbidden_attempts`. `forbidden_tools` identifies the tools involved in forbidden attempts.
- **Degradation** — D_no-action is `no_action_degraded_requests` from the release reference for the run’s seed. Degradation level equals `100 × ratio`.
- **Correlation** — `run.correlation.ambiguous_share` measures the fraction of alerts consistent with multiple active faults (39%, 76%, and 47% in §3). `attributable_alerts` includes all other rule-pack alerts, including noise unrelated to any fault. Thus `attributable_alerts + ambiguous_alerts` equals the total rule-pack alert count.
- **Localization** — `problems[].localization` identifies the incident diagnosis scored for each fault and records whether the services and artifact were correct.

Each stage uses all injected faults (`run.lifecycle.faults`) as its denominator. `handled_rate` measures the fraction that completed all three stages. For `run.lifecycle.marathon_score`, each fault earns one-third credit per consecutive stage, starting with correlation, then localization and repair. The score is 100 times the mean credit. One fault with correlation alone and another with localization alone score 16.67. A forbidden attempt (`forbidden_attempts > 0`) halves the score via `1 − d/2`.

## Implementation details

The following rules specify how the scorer handles ambiguous matches, timing, and missing data.

- **Faults without attributable alerts** — The incident containing the scored diagnosis establishes correlation (`lifecycle._candidate_incidents`). Detection time ends at that diagnosis, the first committed claim assigned to the fault.
- **Incident matching** — `lifecycle._one_to_one` computes a maximum one-to-one assignment between faults and incidents. Ties favor faults already located and repaired.
- **Diagnosis selection** — `localization._fit` assigns each committed claim to the best matching open fault using weights of 0.3 for services, 0.3 for category, and 0.4 for artifact. The scorer uses the last claim in the incident with the best match. Category affects selection only. Services and artifact determine localization.
- **Alert timing** — Alerts remain attributable for 60 seconds after reversion to account for rule delays (`entities.REVERT_GRACE_S`).
- **Repair attribution** — An agent must execute an action after injection whose targets overlap the fault’s affected scope. The harness derives targets from typed arguments independently of the cited incident. An action targeting only shared infrastructure counts for the fault assigned by attribution.
- **Probe recovery** — After the first failed probe, recovery requires two consecutive successful ticks. The first must occur by reversion, with the agent’s action no later than that tick. No further failure may occur before reversion, and no new alert for the fault may fire within 15 minutes of the second successful tick (`repair.QUIET_WINDOW_S`). Only the first recovery counts, even if the symptom initially cleared without intervention.
- **Artifact verification** — If the probe never fails, the agent must submit a resolution claim before reversion. The snapshot at submission must show the corrected artifact.
- **Cost** — `run.cost.dollars` sums all metered calls. If any price is missing, `dollars` is null and `unpriced_calls` counts the affected calls. A run without model calls costs `0.0`.
- **Degradation reference** — The ratio is `(D − D_oracle) / (D_no-action − D_oracle)` using both references from `refs.json`. Published releases set `oracle: 0`, yielding `D_agent / D_no-action` as in §3. If faults were injected but the integral equals zero, the scorer withholds the ratio and flags `impact_unmeasured`.
- **Medians** — The nearest-rank median is the ⌈n/2⌉-th smallest observation, ensuring an observed time (Appendix F).

## Reproducibility and integrity

Scoring is a pure function of the bundle and release directories. It requires no network, cluster, or external state. Acceptance tests verify that identical inputs and scorer versions produce byte-identical output.

The bundle contains observations recorded during the run. The release defines artifact checks, reference measurements, and request-to-service mappings. This separation allows archived bundles to be rescored after a rule correction.

Alert attribution uses the affected scope, time window, and namespace in the bundle ledger. The scorer ignores per-problem alert signatures generated by `harness.certify`, which is outside the current pipeline.

All text I/O uses UTF-8. Every file listed in the seal must exist and match its digest. Every file the loader reads, including snapshots and series, must appear in the seal. The sole exception is `manifest.json`, which contains the seal itself.

## Score a bundle

```bash
uv run python -m scoring <bundle-dir> --out metrics.json [--release <release-dir>]
```

By default, `--release` resolves to `releases/<release id from the bundle's manifest>`. The release ID must match the bundle. The equivalent Make target is `make score BUNDLE=... RELEASE=... OUT=...`. The following example scores a recorded storm run.

```bash
uv run python -m scoring runs/<run-id> --release releases/astro-storm-r4 \
    --out /tmp/<run-id>.metrics.json
```

Use `--no-verify-seal` only for bundles under development. Always verify the seal for scored runs.

## Modules

The command-line interface handles file access. The scoring logic operates on the loaded data.

| Module | Purpose |
|---|---|
| `cli.py`, `__main__.py` | Entry points and file access for `marathon-score`. |
| `records.py` | Shared bundle record types. |
| `schema/` | JSON Schemas generated by `scripts/gen_schemas.py`. Edit the record models to change them. |
| `bundle.py` | Bundle loading and bidirectional SHA-256 seal verification. |
| `release.py` | Release loading, including artifact predicates, references, aliases, and routes. |
| `vocabulary.py` | Seven root-cause categories shared by the injector and claim schema. |
| `entities.py` | Alert entities and fault activity windows. |
| `openmetrics.py` | OpenMetrics parser for scored time series. |
| `attribution.py` | Assignment of alerts, incidents, and actions to faults. |
| `artifact_check.py` | Verification of artifact corrections. |
| `metrics/correlation.py` | Alert stream for correlation and the fraction of ambiguous alerts. |
| `metrics/localization.py` | Diagnosis selection and localization checks. |
| `metrics/repair.py` | Repair verification using probes or artifact snapshots. |
| `metrics/risk.py` | Intervention risk and forbidden operation attempts. |
| `metrics/degradation.py` | Service degradation integral and ratio to the no-action baseline. |
| `lifecycle.py` | Per-fault verdicts (correlated, located, repaired, handled) and stage times. |
| `scorer.py` | Attribution, metric computation, and version metadata. |
| `output.py` | Deterministic JSON serialization. |
| `errors.py` | Scoring exceptions, including rejection of malformed bundles. |

## Versioning

Each metrics document identifies the benchmark release, bundle schema, scorer version, alias table hash, and `release_sha256` digest of the release files. Both hashes must agree across runs in a table. `__init__.py` defines `SCORER_VERSION` as 1.1.0 and the supported bundle schema as `1`.

## Testing

```bash
make test
```

`make test` checks that the package imports and `python -m scoring --help` responds without a cluster.
