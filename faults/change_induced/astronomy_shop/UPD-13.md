# UPD-13 — currency: load the rate card from configuration

> **SoCC'22 main type:** configuration · **subtype:** Configuration change
> **Service:** `currency` · **Carrier:** image (module default) + `ENV`
> **Origin:** authored through `problems/tools/autopatch`, then measured by the same pipeline


> **Problem-candidate status:** measured Change Engine artifact. The authoring qualification
> documented below passed, but release certification has not run. This record is neither a
> certified library entry nor a canonical benchmark problem.
> **Historical authoring label:** `UPD-15`. Renumbering changes the current candidate id only.

## What this update ships

The existing exchange rates are compiled into the binary, so revising them needs a release. The
proposed update makes them configuration:

1. **`CURRENCY_RATES` supplies the rate card**, in the authored `CODE:RATE` format.
2. **The built-in card is the fallback** for a deployment that has not set it yet, parsed by the
   same function so there is one code path rather than two.
3. **A currency absent from the configured card is refused**, with `FAILED_PRECONDITION`, instead of taking whatever
   `operator[]` inserts — which was `0.0`, and produced `inf` after the division.

Base: `astronomy-shop` at `22814263`. Patch: `UPD-13.patch` (1 file, +51 / −37).

## Where the defect sits

The fallback is the path nobody runs.

```cpp
const std::string kDefaultRates =
    "EUR:1.0, USD:1.1305, JPY:126.40, BGN:1.9558, ...";
...
while (std::getline(stream, entry, ','))
{
  auto colon = entry.find(':');
  rates[entry.substr(0, colon)] = std::stod(entry.substr(colon + 1));
}
```

The card is written with `", "` between entries, the way a rate card is written to be read. The
parser splits on `,` and does not trim, so **every key after the first carries a leading space**:

```
parsed keys:  ['EUR', ' USD', ' JPY', ' BGN', ...]
intact:       ['EUR']          — one of thirty-three
```

`EUR` survives because it is first and has no separator in front of it. Every other code is stored
under a name no lookup will ever ask for.

Nothing about this is visible in development. The feature being tested *is* `CURRENCY_RATES`, so a
developer sets it, and a correctly-formatted value parses correctly. The configuration rollout is a
separate step from the image rollout, so in production **the fallback runs for the first time** —
and it is the only string the parser was never given.

## What it produced

Two-site cluster, five-minute control and treatment windows, both active namespaces.

| | control | injected |
|---|---:|---:|
| `no published rate for currency` (currency) | **0** | **29** |
| `refusing to convert` (currency) | 0 | 29 |
| `/api/checkout` served per minute | 7.4 | **2.8** |
| `/api/checkout` 5xx per minute | 0.0 | **4.3** |

### It clears the bar at every counting layer

```
candidate        5xx/min      L0      L1      L2      L3   L0 verdict   strictest verdict
UPD-13          0.0    17.4    17.4    11.6    11.6   pass:err     pass:err
```

Against a bar of 10 new error lines per minute. The `5xx/min` column is the bar's own limb, which
reads frontend-proxy access logs and is not emitted on this substrate; the 4.3/min above is the
per-endpoint substitute channel and is reported because it is measured.

### What the workload does and does not exercise

The load generator converts to **two** currencies — `USD` at roughly 17.8/min and `CAD` at 2.3/min.
Both are refused, because both sit behind the first entry. `EUR` is never requested, so the one code
that still works is the one nobody asks for.

This is why the defect does not depend on how busy the window is: it is not a rate, it is every
conversion that is not `EUR`. That was established before the run, by parsing the default card
offline and listing which keys survive.

## Provenance

The first C++ artifact in the corpus. Authored against the corpus rather than by hand, then put
through the same gates as everything else — `git apply --check`, a real image build (30 seconds; the
`opentelemetry-cpp` layer is cached and only `currency` recompiles), an anchor grep proving the
strings reached the image *and* failing on the unpatched image, injection into both sites, and a
control window that held zero of the signature.


## Historical authoring validation

This Change Engine candidate was qualified by applying [`UPD-13.patch`](UPD-13.patch) to the
pinned source revision named above and building the `currency` image. The authoring pipeline verified the
following patch-introduced literal evidence in the built image or images: `currency` → `no published rate for currency`.

Each recorded literal was present in the patched image and absent from the baseline image.

Historical qualification used stock traffic in one fixed 300-second control window and one fixed
300-second treatment window. The observed effect and applicable qualification basis are reported
above. Renumbering did not rebuild or re-measure the unchanged patch.

This is evidence for the historical source pin only. It is not a current-`main` rebuild or live
validation, and it is not benchmark certification.

## Quality assessment

| Dimension | Assessment |
|---|---|
| Patch payload | Passed at authoring time: the patch applied, the target image built, and each patch-only anchor was present in the image and absent from baseline. |
| Trigger and control | The documented deployed-input predicate was checked before authoring; the target signature was absent from the paired control window. |
| Qualification basis | **Strict L3 error-event limb.** Passed at 11.6 attributable events/min against the 10.0/min authoring threshold. |
| Signal quality | Thin pass with a +1.6/min measured margin. |
| Change realism | The payload moves the real currency rate table behind configuration; the fallback card and its grammar are authored. |
| Measurement breadth | One 300-second control/treatment pair; five-seed variance was **not measured**. |
| Benchmark certification | **Not run.** No golden fix or artifact oracle is supplied, and the frozen rule pack and certified causal cone have not been derived. |

This evidence supports a measured authoring candidate. It does not make the record a certified or
canonical benchmark-library problem.
