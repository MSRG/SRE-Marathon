# Faults and problem artifacts

This directory contains the problem artifacts, runtime cards, and injectors used to
apply and recover faults in Astronomy Shop, Online Boutique, and Train Ticket.

## Layout

| Path | Purpose |
|---|---|
| [`change_induced/`](change_induced/README.md) | Problem descriptions, source/configuration patches, and authoring records |
| [`cards-as/`](cards-as/) | Astronomy Shop runtime cards |
| [`cards-ob/`](cards-ob/) | Online Boutique runtime cards |
| [`cards-tt/`](cards-tt/) | Train Ticket runtime cards |
| [`catalog.py`](catalog.py) | Fault keys and their injector implementations |
| [`director.py`](director.py) | Scheduled apply/recover and the execution journal |
| [`sample_run/`](sample_run/) | Short runnable examples |

Direct-fault cards live at `<card-tree>/<category>/<family>/<scope>/<id>.yaml`.
Patch cards live at `<card-tree>/code-patch/<category>/<id>.yaml`. Each card names a
concrete target; the Director does not expand problem templates at runtime.

## From an artifact to an injection

A runtime card supplies `problem_id`, `fault_key`, `category`, `targets`, allowed
`sites`, and a `mechanism`. The catalog resolves its fault key to an injector.

- Astronomy update keys (`patch.UPD-*`) use
  [`patch_actuator.py`](patch_actuator.py) and the build/rollout implementation in
  [`patch_campaign/`](patch_campaign/README.md). Source comes from
  `MIRAGE_FORK_REPO`, defaulting to `third_party/SRE-Marathon-services/astronomy-shop/`.
- OB/TT update keys (`patch.OB-UPD-*` and `patch.TT-UPD-*`) use
  [`app_patches.py`](app_patches.py) and
  [`app_patch_actuator.py`](app_patch_actuator.py). Source comes from
  `MIRAGE_SERVICES_REPO`, defaulting to `third_party/SRE-Marathon-services/`. The injector reads the supplied patch, builds source changes, and
  carries manifest changes onto the live objects.
- Direct-fault keys use the actuator registered in the catalog. Recovery restores
  the state saved for that injection.

The patch and its source revision are inputs to reproduction. Generating new
problems or regenerating cards is not required to run the committed assets.

AS, OB, and TT use the same catalog -> Director -> apply/recover interface.
Portable Kubernetes faults share `service_actuators.py`. Update patches use the
application-specific builders described above; a shared interface does not mean
that their source trees, Dockerfiles, or manifest rendering are interchangeable.

## Site bindings

OB and TT declare their site-to-namespace mapping in the `sites` field of their
[OB profile](../envs/apps/online-boutique/mirage-online-boutique.json) and
[TT profile](../envs/apps/train-ticket/mirage-train-ticket.json).

| Application | `z-a` | `z-b` |
|---|---|---|
| AS | `astronomy-shop-a` | `astronomy-shop-b` |
| OB | `online-boutique-a` | `online-boutique-b` |
| TT | `train-ticket-a` | `train-ticket-b` |

The OB/TT deploy commands accept `--site z-a`, `--site z-b`, or `--site both`.
Omitting it selects the primary site (OB on z-a, TT on z-b). When using
kind, TT image loading also accepts `--site both` so both zones receive the images.
The collector and log-agent namespace lists include the configured sites.

All three applications use `*-a` / `*-b` namespaces. Older OB/TT configurations
must replace `online-boutique` with `online-boutique-a` and `train-ticket` with
`train-ticket-b`; those unsuffixed names remain application IDs, not namespace aliases.
An existing installation requires deployment into the new namespaces and migration
of any data that must be retained. This configuration change does not move live resources.

For example, after installing both OB sites, generate and inspect a schedule:

```sh
uv run python -m faults.schedule_generate --app ob --site both --n 1 --seed 7 \
  --out /tmp/ob-both.yaml
uv run python -m faults.director --schedule /tmp/ob-both.yaml --dry-run --compression 1000
```

Use `--app tt` or `--app as` for the other applications. The generator writes the
application and its namespaces; the Director expands `both` into two independent
apply/recover legs. An OB/TT patch without an application field also resolves its
application from its patch ID. Conflicting applications or namespaces are refused.
CoreDNS mutations share a cluster-wide recovery lock and allow one injection leg
at a time. The generator excludes them from `both`, and the Director rejects a
hand-written two-leg DNS schedule before applying either leg.

The sites must already exist for a live run. Site eligibility is configuration,
not evidence of a live sweep on that site: existing OB/TT measurements were made
on their primary sites. The additional bindings have offline regression tests;
they have not had a new dual-site live validation. These bindings deploy independent
instances, not AS's replicated state and failover topology. Frozen releases retain
their recorded single-site scope.

## Select an experiment

The experiment libraries are
[`library-as.yaml`](../harness/configs/problems/library-as.yaml),
[`library-ob.yaml`](../harness/configs/problems/library-ob.yaml), and
[`library-tt.yaml`](../harness/configs/problems/library-tt.yaml). They attach the
probe, expected culprit, and other experiment metadata to a problem. The selected
release and episode configuration determine what a scored run actually uses.

A card's `schedulable` flag records actuator eligibility. A library row's flag
records admission to that experiment pool; the flags need not agree. Candidates
and refusals remain recorded with their evidence. Authoring validation, admission,
and scored evaluation are different stages; consult the applicable records.
The publication snapshot does not include the historical measurement journals.

For scored experiments, see the [harness instructions](../harness/README.md). The standalone
`faults.schedule_generate` command samples runtime cards; it does not establish
library admission or benchmark certification.

For a new OB/TT episode, select its per-site template; for example:

```sh
uv run python -m harness.schedule --library harness/configs/problems/library-ob.yaml \
  --template harness/configs/templates/ob-z-b.yaml --seed 7 --n 20 \
  --out /tmp/ob-z-b-seed7.yaml
```

Templates `ob-z-a`, `ob-z-b`, `tt-z-a`, and `tt-z-b` use distinct namespaces and
release IDs. Port forwards use 8090/8092 for OB z-a/z-b and 8093/8091 for TT z-a/z-b.
Prometheus and workload alerts cover both sites, and the storm runner restores the
selected site. These are environment templates for validation; they supply no live
measurement or reference score. Validate the selected site before a scored run and
render a new release rather than replacing a frozen one. Each episode uses one site.

## Inspect a Director schedule

From the repository root, validate the saved timeline without cluster calls:

```sh
uv run python -m faults.director \
  --schedule faults/sample_run/smoke-short.yaml --dry-run --compression 1000
```

A live Director run requires an already deployed, healthy application and its
pinned dependencies. It records actual apply and recovery events; it does not
install the environment. Serial validation schedules are preserved in [`runs/card-cert/schedules/`](../runs/card-cert/schedules/).
Saved short demo schedules illustrate execution and should not be treated as proof
that an alert had sufficient time to fire. Use the
problem's measured workload and observation window when reproducing its evidence.

Problem descriptions, patches, and expected answers are control-plane assets.
Agent-facing tools must retain the repository's access boundary when exposing
application source or telemetry.

Outstanding compatibility work is listed in [REMAINING.md](../REMAINING.md#3-fault-assets-and-site-compatibility).
