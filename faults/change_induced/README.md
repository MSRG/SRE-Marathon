# Change-induced problems

Each problem documents an intended source or configuration update, the defect it introduces, a request that reproduces it, and the observed behavior. Apply the supplied change to the recorded revision of Astronomy Shop, Online Boutique, or Train Ticket.

## Find a problem

| Directory | Contents |
|---|---|
| [`astronomy_shop/`](astronomy_shop/) | Astronomy Shop updates: `UPD-*.patch` and matching problem descriptions |
| [`online_boutique/`](online_boutique/) | Online Boutique updates: `OB-UPD-*.patch`, `.yaml`, and `.md` |
| [`train_ticket/`](train_ticket/) | Train Ticket updates: `TT-UPD-*.patch`, `.yaml`, and `.md` |
| [`tools/`](tools/) | Shared reproduction helper scripts; per-problem instructions remain authoritative |
| [`base/`](base/) | Earlier source-patch and configuration examples, with their own application instructions |

For example, [OB-UPD-001](online_boutique/OB-UPD-001.md) describes a recommendation indexing error. The [patch](online_boutique/OB-UPD-001.patch) introduces the defect. The [record](online_boutique/OB-UPD-001.yaml) lists the source commit, patch digest, requests, and results for the control, treatment, and recovery phases.

## Reproduce a problem

1. Read the Markdown description and any accompanying YAML record. Use the current filename to select the artifact and the recorded repository and commit to reproduce it. Historical labels document provenance.
2. Inspect the patch. In a clean checkout of the recorded revision, run `git apply --check /absolute/path/to/problem.patch` followed by `git apply /absolute/path/to/problem.patch`.
3. Apply each change independently to its baseline. Follow the problem’s deployment instructions to rebuild affected service images or update the specified manifests and configuration.
4. Send the documented request, compare the response with the expected behavior, and restore the original image and configuration. The record describes the measurement environment.

Some examples in `base/` use JSON configuration files instead of unified diffs. Follow the instructions included with each problem.

## Runtime integration and evidence

The YAML records beside OB/TT patches describe the author's measured artifacts.
They are distinct from the Director's runtime cards in [`../cards-as/`](../cards-as/),
[`../cards-ob/`](../cards-ob/), and [`../cards-tt/`](../cards-tt/).
The [faults overview](../README.md) explains the catalog, injectors, and experiment
libraries that consume them.

Authoring measurements, actuator verification, library admission, and scored results represent separate stages. Check the runtime card and experiment library for current eligibility. A successful build or a comparison of healthy and faulty behavior alone establishes neither repair correctness nor benchmark completion. Keep problem descriptions and expected answers inaccessible to agents.

Use `faults/change_induced/` for current artifacts. Historical records may reference former `problems/` paths or discontinued authoring tools.
