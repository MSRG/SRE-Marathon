# Faults and problem artifacts

This directory contains the problem definitions, runtime cards, and injectors for applying and reverting faults in Astronomy Shop (AS), Online Boutique (OB), and Train Ticket (TT).

## Layout

| Path | Purpose |
|---|---|
| [`change_induced/`](change_induced/README.md) | Problem descriptions, source/configuration patches, and authoring records |
| [`cards-as/`](cards-as/) | Astronomy Shop runtime cards |
| [`cards-ob/`](cards-ob/) | Online Boutique runtime cards |
| [`cards-tt/`](cards-tt/) | Train Ticket runtime cards |
| [`catalog.py`](catalog.py) | Fault keys and their injector implementations |
| [`director.py`](director.py) | Scheduled injection, recovery, and execution logs |
| [`sample_run/`](sample_run/) | Short runnable examples |

Direct-fault cards use `<card-tree>/<category>/<family>/<scope>/<id>.yaml`. Patch cards use `<card-tree>/code-patch/<category>/<id>.yaml`. Each card specifies a concrete target because the Director requires fully resolved problems at runtime.

## Fault injection

A runtime card supplies `problem_id`, `fault_key`, `category`, `targets`, allowed
`sites`, and a `mechanism`. The catalog resolves its fault key to an injector.

- Astronomy Shop updates (`patch.UPD-*`) use [`patch_actuator.py`](patch_actuator.py) and the [patch campaign](patch_campaign/README.md) build and rollout logic. `MIRAGE_FORK_REPO` defaults to `third_party/SRE-Marathon-services/astronomy-shop/`.
- OB and TT updates (`patch.OB-UPD-*` and `patch.TT-UPD-*`) use [`app_patches.py`](app_patches.py) and [`app_patch_actuator.py`](app_patch_actuator.py). The injector builds the patched source and applies manifest changes to live resources. `MIRAGE_SERVICES_REPO` defaults to `third_party/SRE-Marathon-services/`.
- Direct faults use the actuator registered in the catalog. Recovery restores the state saved for that injection.

To reproduce a fault, use the supplied patch and its recorded source revision. The existing problems and cards are ready to use.

All three applications use the same catalog and Director interface for injection and recovery. Portable Kubernetes faults share `service_actuators.py`. Update patches require application-specific source trees, Dockerfiles, and manifest generation.

## Site bindings

OB and TT declare their site-to-namespace mapping in the `sites` field of their
[OB profile](../envs/apps/online-boutique/mirage-online-boutique.json) and
[TT profile](../envs/apps/train-ticket/mirage-train-ticket.json).

| Application | `z-a` | `z-b` |
|---|---|---|
| AS | `astronomy-shop-a` | `astronomy-shop-b` |
| OB | `online-boutique-a` | `online-boutique-b` |
| TT | `train-ticket-a` | `train-ticket-b` |

OB and TT deployments accept `--site z-a`, `--site z-b`, or `--site both`. The default is the primary site (z-a for OB and z-b for TT). On kind, TT also supports `--site both` when loading images. The collector and log agent monitor all configured namespaces.

All three applications use `*-a` and `*-b` namespaces. When migrating older configurations, replace the namespace `online-boutique` with `online-boutique-a` and `train-ticket` with `train-ticket-b`. The unsuffixed names remain application IDs only. Redeploy resources in the new namespaces and migrate any required data separately.

After deploying both OB sites, generate and inspect a schedule.

```sh
uv run python -m faults.schedule_generate --app ob --site both --n 1 --seed 7 \
  --out /tmp/ob-both.yaml
uv run python -m faults.director --schedule /tmp/ob-both.yaml --dry-run --compression 1000
```

Use `--app tt` or `--app as` for the other applications. The generator records the application and namespaces. The Director handles injection and recovery independently at each site for `both`. It can infer a missing OB or TT application from the patch ID and rejects conflicting applications or namespaces.

CoreDNS changes require a cluster-wide recovery lock. The generator excludes these changes from `both` schedules. The Director rejects manual dual-site DNS schedules before either injection.

Deploy the selected sites before running an experiment. Existing OB and TT measurements cover only the primary sites. Additional site bindings have offline regression coverage but lack live dual-site validation. OB and TT sites operate independently, without Astronomy Shop’s state replication or failover. Frozen releases retain their original single-site scope.

## Select an experiment

The experiment libraries are
[`library-as.yaml`](../harness/configs/problems/library-as.yaml),
[`library-ob.yaml`](../harness/configs/problems/library-ob.yaml), and
[`library-tt.yaml`](../harness/configs/problems/library-tt.yaml). They attach the
probe, expected culprit, and other experiment metadata to a problem. The selected
release and episode configuration determine what a scored run actually uses.

On a card, `schedulable` indicates actuator eligibility. In a library, it indicates admission to that experiment pool. These values can differ. Check the corresponding records for authoring validation, admission decisions, and scored results. Candidate and rejection evidence is retained, though historical measurement journals are excluded from the publication snapshot.

For scored experiments, see the [harness instructions](../harness/README.md). The standalone
`faults.schedule_generate` command samples runtime cards; it does not establish
library admission or benchmark certification.

For a new OB or TT episode, select the template for the target site.

```sh
uv run python -m harness.schedule --library harness/configs/problems/library-ob.yaml \
  --template harness/configs/templates/ob-z-b.yaml --seed 7 --n 20 \
  --out /tmp/ob-z-b-seed7.yaml
```

Each template (`ob-z-a`, `ob-z-b`, `tt-z-a`, `tt-z-b`) specifies a distinct namespace and release ID. For z-a and z-b respectively, the forwarded ports are 8090 and 8092 for OB and 8093 and 8091 for TT. Prometheus and workload alerts cover both sites. Each episode targets one site, which the runner restores afterward.

Templates define the validation environment only. Validate the site and generate a new release before scoring. Preserve existing frozen releases.

## Inspect a Director schedule

Validate the saved timeline offline from the repository root.

```sh
uv run python -m faults.director \
  --schedule faults/sample_run/smoke-short.yaml --dry-run --compression 1000
```

Before running the Director, deploy the application and its pinned dependencies and verify their health. The Director records injection and recovery events. See the [serial validation schedules](../runs/card-cert/schedules/). Short demos illustrate execution but may end before alerts fire. To reproduce measurements, use the documented workload and observation window.

Keep problem descriptions, patches, and expected answers restricted to the control plane. Agent tools must enforce this boundary when exposing source code or telemetry.

Outstanding compatibility work is listed in [REMAINING.md](../REMAINING.md#3-fault-assets-and-site-compatibility).
