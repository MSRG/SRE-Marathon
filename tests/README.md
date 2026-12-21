# `tests/` — the offline smoke suite

This is the check that a checkout can load and start. It does not need a cluster, Docker, or
provider credentials.

```bash
make test                # uv run pytest
```

What it covers:

- The published packages and agent entry points import.
- `scoring`, `analysis`, `harness`, and `faults.director` answer `--help`.
- Every episode config under `harness/configs/eval/` parses.
- Every release under `releases/` parses.

Provider credentials are stripped for the session (`conftest.py`), so a shell left over from a
live episode cannot turn this suite into a paid call.
