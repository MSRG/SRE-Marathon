# Change-induced problems

This directory contains authored source and configuration changes for Astronomy
Shop, Online Boutique, and Train Ticket. Each problem describes an intended
update, the defect it introduces, a reproducing request, and the observed behavior.
Apply the supplied artifact to its recorded source revision; no problem generation
step is required.

## Find a problem

| Directory | Contents |
|---|---|
| [`astronomy_shop/`](astronomy_shop/) | Astronomy Shop updates: `UPD-*.patch` and matching problem descriptions |
| [`online_boutique/`](online_boutique/) | Online Boutique updates: `OB-UPD-*.patch`, `.yaml`, and `.md` |
| [`train_ticket/`](train_ticket/) | Train Ticket updates: `TT-UPD-*.patch`, `.yaml`, and `.md` |
| [`tools/`](tools/) | Shared reproduction helper scripts; per-problem instructions remain authoritative |
| [`base/`](base/) | Earlier source-patch and configuration examples, with their own application instructions |

For example, [OB-UPD-001](online_boutique/OB-UPD-001.md) describes a recommendation
indexing error. Its [patch](online_boutique/OB-UPD-001.patch) contains the injected
change; its [record](online_boutique/OB-UPD-001.yaml) identifies the source commit,
patch digest, requests, and recorded control/treatment/recovery results.

## Read and reproduce

1. Read the problem's Markdown description and its YAML record, when present.
   Use the recorded source repository and commit, rather than the latest upstream
   checkout. Historical authoring labels are provenance; use the current filename
   to select an artifact.
2. Inspect the patch. From a clean checkout of the recorded source revision, run
   `git apply --check /absolute/path/to/problem.patch` and then
   `git apply /absolute/path/to/problem.patch`.
3. Follow that problem's build and deployment instructions. Source changes require
   a rebuilt service image; configuration changes require the specified manifest
   or configuration update. Apply each problem independently to its baseline.
4. Send the documented request, compare the observed behavior with the expected
   contract, then restore the original image and configuration. The problem record
   states the environment in which its measurements were obtained.

Some base configuration examples use JSON instead of a unified diff; follow their
individual instructions. Build commands, patches, and expected behavior remain
with each problem so a collaborator can reproduce it directly.

## Runtime integration and evidence

The YAML records beside OB/TT patches describe the author's measured artifacts.
They are distinct from the Director's runtime cards in [`../cards-as/`](../cards-as/),
[`../cards-ob/`](../cards-ob/), and [`../cards-tt/`](../cards-tt/).
The [faults overview](../README.md) explains the catalog, injectors, and experiment
libraries that consume them.

Authoring measurements, actuator verification, library admission, and scored
benchmark results are separate evidence. An authoring record's status is historical;
use the runtime card and selected experiment library for their respective status.
A recorded build or healthy/faulty pair does not establish repair correctness or a
completed benchmark evaluation. Problem descriptions and expected answers belong
to the benchmark control plane and are not agent-visible incident inputs.

`faults/change_induced/` is the asset location. Historical provenance may name the
former `problems/` paths or authoring tools that are no longer shipped. Those names
describe the recorded run; use the directories above for current reproduction.
