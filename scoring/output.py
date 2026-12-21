"""Canonical serialization of a metrics document.

Determinism is the scorer's contract, and floats are where it would quietly break: the same
arithmetic can land on a different last bit across platforms. Rounding to a fixed precision before
serializing makes "score twice, get byte-equal output" true across hosts, not just within one.
"""

import json
from typing import Any

FLOAT_PRECISION = 6


def to_json(document: dict[str, Any]) -> str:
    """Serialize with sorted keys, fixed float precision, and a trailing newline."""
    return json.dumps(_canonical(document), indent=2, sort_keys=True) + "\n"


def _canonical(value: Any) -> Any:
    if isinstance(value, float):
        rounded = round(value, FLOAT_PRECISION)
        # Normalize -0.0, which serializes differently from 0.0 but compares equal to it.
        return rounded + 0.0
    if isinstance(value, dict):
        return {key: _canonical(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonical(item) for item in value]
    return value
