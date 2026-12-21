# SRE-Marathon-services

The application sources SRE-Marathon builds its images from, vendored into this repository. Each
tree is a plain export of one commit of the services repository, not a git checkout: it has no
history, and a `SOURCE_COMMIT` file names the commit it was exported from. Nothing here needs a
separate checkout. The benchmark reads these trees through `harness/source_tree.py`, which reports
an export's commit from its `SOURCE_COMMIT`, treats it as never dirty, and hashes a subtree the way
git would, so the image pins verify against it.

| Tree | Application | Upstream | Language mix | `SOURCE_COMMIT` |
|---|---|---|---|---|
| `astronomy-shop/` | the Astronomy Shop: the OpenTelemetry Demo fork with the benchmark's seeded defects | [open-telemetry/opentelemetry-demo](https://github.com/open-telemetry/opentelemetry-demo) | Go, Java, .NET, Node.js, Python, Rust, and others | `astronomy-shop/SOURCE_COMMIT` (`fb4c5b04…`) |
| `online-boutique/` | Online Boutique (11 services) | [GoogleCloudPlatform/microservices-demo](https://github.com/GoogleCloudPlatform/microservices-demo) | Go, C#, Java, Node.js, Python | `SOURCE_COMMIT` at this root (`ef3aa8d7…`) |
| `train-ticket/` | Train Ticket (~41 services) | [FudanSELab/train-ticket](https://github.com/FudanSELab/train-ticket) | Java, with a few Node.js and Python services | same |

Each tree keeps its upstream `LICENSE` and `README.md` unchanged.

## Provenance

The Online Boutique and Train Ticket trees were imported into the services repository as squashed
snapshots of their upstreams, and the benchmark's instrumentation changes were committed on top:

| Tree | Upstream ref | Upstream commit | Imported |
|---|---|---|---|
| `online-boutique/` | tag `v0.10.6` | `5b3a712ab85ccb8f6f7cd5b720d36ba9a8d041eb` | 2026-09-02 |
| `train-ticket/` | `master` | `313886e99befb94be6cd45f085c98e0019f59829` | 2026-09-02 |

The image pins record the exported commit: `envs/apps/astronomy-shop/image-pin.json` names
`fb4c5b04…`, and `envs/apps/online-boutique/image-pin.json` and `envs/apps/train-ticket/image-pin.json`
name `ef3aa8d7…`. The Online Boutique problem records under `faults/change_induced/online_boutique/`
were validated at `ef3aa8d7…` too. The Train Ticket records under
`faults/change_induced/train_ticket/` name `a8bcd2af…`, the services commit the pin held before
`ef3aa8d7…`. `ef3aa8d7…` is the merge of the services repository's PR #1 and its tree is identical
to `a8bcd2af…` (recorded when the pin moved, in commit `553e9cb1` of this repository), so the
records describe this tree; all fifty of their patches apply cleanly to it.

## Using another tree

To build from a checkout of your own instead, set `MIRAGE_FORK_REPO` (the Astronomy Shop tree) or
`MIRAGE_SERVICES_REPO` (the root holding `online-boutique/` and `train-ticket/`). A checkout is read
through git, and a dirty tree is refused unless the build script is told otherwise. After moving to
another commit, rebuild the images so the pins record it (README.md, step 2).

## License

The upstreams are Apache-2.0. Modifications here are under the same license; see the `LICENSE` file
inside each tree.
