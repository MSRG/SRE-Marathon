# Offline tests

Run the test suite from the repository root. It requires no cluster, Docker installation, or provider credentials.

```bash
make test                # uv run pytest
```

The suite imports published packages and agent entry points, checks `--help` for `scoring`, `analysis`, `harness`, and `faults.director`, and parses all experiment configurations in `harness/configs/eval/` and releases in `releases/`.

`conftest.py` removes provider credentials from the test session to prevent unintended charges.
