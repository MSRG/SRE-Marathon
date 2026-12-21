"""Regenerate the committed JSON Schema files from the record models.

The schemas are a published artifact, but the models are the source of
truth. Run this after changing ``scoring/records.py``.

    uv run python scripts/gen_schemas.py
"""

import json
import sys
from importlib import import_module
from pathlib import Path

from pydantic import TypeAdapter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

SCHEMA_DIR = ROOT / "scoring" / "schema"


def main() -> int:
    records = import_module("scoring.records")

    out = SCHEMA_DIR
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for name, model in records.RECORD_TYPES.items():
        path = out / f"{name}.schema.json"
        path.write_text(json.dumps(model.model_json_schema(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
        written.append(path.name)
    path = out / "claim.schema.json"
    path.write_text(
        json.dumps(TypeAdapter(records.Claim).json_schema(), indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    written.append(path.name)
    print(f"bundle schema {records.SCHEMA_VERSION}: wrote {len(written)} files to {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
