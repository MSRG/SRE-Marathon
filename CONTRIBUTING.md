# SRE-Marathon Contribution Guideline

This guideline is for engineers who contribute to SRE-Marathon. It covers how to make commits,
open a pull request (PR), review, and merge, plus the rules that keep the benchmark's results
trustworthy. To set up a host and run the benchmark, follow `README.md`.

SRE-Marathon produces numbers that other people will cite. Every published number must be
traceable to the code, data and run that produced it. That is the reason behind most rules below.

`publish-2027` is the active branch and the base for all new work. `main` holds the ICLR 2027
history; do not open PRs against it unless a maintainer asks.

---

## 1. Workflow

### 1.1 Branch

```bash
git fetch origin
git switch -c <handle>/<short-topic> origin/publish-2027
```

One branch is one topic. Rebase onto `publish-2027` before review starts; after that, add commits
instead. Never force-push a branch that someone else has commits on.

### 1.2 Commit

A PR may hold one commit or several. **Each commit is one functional unit**: a change a reviewer
can understand and a maintainer could revert on its own.

- Commits that do the same or similar things are squashed into one. So are "fix typo" and
  "address review" commits (`git commit --fixup <sha>`, then
  `git rebase -i --autosquash origin/publish-2027`).
- A move or rename, a formatting-only change, and generated data each go in their own commit.
- Every commit passes `make lint && make test`.

The subject says what the code does **after** the change, in about 72 characters. The body says
why, what changed, and what you verified and did not verify.

```text
<area>: <what is true after this commit>

<What was wrong or missing.>
<What the change does now.>
<How you verified it, and what you did not verify.>
```

Write "Refuse a pin the nodes cannot pull", not "Fixed bug" or "Update run-storm.sh". The
`<area>:` prefix (`harness:`, `scoring:`, `faults:`, `docs:`) is optional. Add a
`Co-Authored-By` trailer when an AI agent co-wrote the commit.

### 1.3 Open a PR

Before opening, check that the base is `publish-2027` and that
`git diff --stat origin/publish-2027...HEAD` shows only the files you meant to change.

A PR tells **one story** that fits in its title. If the title needs "and", or the PR mixes a
refactor, a feature and generated data, split it. Large generated data (a release, a schedule)
goes in its own PR, which names the command that produced it.

```markdown
<One or two sentences: what changes, and why.>

## What changes
- <behavior, with the file or command that carries it>

## Verification
- **Offline:** `make lint` clean; `make test` gives N passed.
- **Live:** <command, cluster, result>, or "not exercised live".
- **Not exercised:** <paths you did not run, or "nothing">.
```

The **Not exercised** line is required. Open the PR as a draft until it is ready for review.

### 1.4 Review

**Author:** answer every comment. When you fix one, reply with the commit that fixed it. When you
disagree, say why. Push fixes as new commits during review, and squash them before merge.

**Reviewer:** respond within one working day. Label comments `blocking:`, `suggestion:`,
`question:` or `nit:`. Check the benchmark rules (section 2) first, then correctness, then
design, then style. Check that the Verification claims match what you can reproduce.

### 1.5 Merge

A PR is ready to merge when:

- someone other than the author has approved it, and a maintainer has approved any change to
  scoring, releases or the fault library;
- every `blocking:` comment is resolved;
- it has been open for at least one working day (trivial fixes excepted);
- each commit is one functional unit, and affected READMEs are updated.

A maintainer merges with a merge commit. Never merge your own PR without approval.

---

## 2. Benchmark rules

Breaking one of these is a blocking review finding.

- **The scorer is a pure function.** `scoring/` never touches a cluster or the network, and does
  not import from `envs/`, `harness/` or `third_party/`. The same bundle and scorer version give
  byte-identical output.
- **Releases are frozen once scored.** To change a scoring input, render a new release under a
  new ID with `python -m harness.render_release`. Never edit a scored release in place.
- **Never hand-edit generated files**: image pins, rendered releases, `refs.json`, run bundles,
  `metrics.json`, aggregated results. Regenerate them, and name the command in the commit.
- **Numbers are honest.** Randomness takes an explicit seed. Every reported number comes from a
  metrics file or log. Failed runs are excluded *and* reported.
- **The agent never sees the answers**: not the fault ledger, the seeding metadata, or the
  grading predicates.
- **Never commit** `.env`, keys, kubeconfigs, `runs/`, host-only edits (such as a pin re-pointed
  at one cluster's registry), or internal detail such as hostnames, IPs and personal run notes.

---

## 3. Code, tests and docs

**Code** is lean, typed and domain-shaped. Ruff enforces formatting (`make fmt`). Use modern
typing (`X | None`), dataclasses for internal data, and Pydantic only at external boundaries.
Avoid interfaces with one implementation, wrappers that add nothing, options for callers that do
not exist, silent `except`, and comments that narrate the code.

**Tests:** `make test` runs the offline smoke suite in `tests/smoke/`, with no cluster and no
credentials. Add a smoke check for anything new that must load (a CLI, config, release or
profile). Behavior that needs a cluster is verified live and reported in the PR.

**Docs** are in English, one idea per sentence, with notation defined on first use. Update the
affected README in the same PR as the behavior change.

**Shared clusters:** announce live runs, stay in your own namespaces and ports, run long episodes
in `tmux`, and leave no fault injected when you finish.

---

## References

Adapted from the Linux kernel's
[Submitting patches](https://docs.kernel.org/process/submitting-patches.html), Google's
[Standard of Code Review](https://google.github.io/eng-practices/review/reviewer/standard.html),
the Kubernetes [PR guide](https://www.kubernetes.dev/docs/guide/pull-requests/),
[How to Write a Git Commit Message](https://cbea.ms/git-commit/), and
[Conventional Comments](https://conventionalcomments.org/).
