"""The embedder behind cross-memory resonance: `BAAI/bge-small-en-v1.5` through ONNX Runtime."""

import sys
from collections.abc import Sequence
from itertools import combinations
from pathlib import Path

import numpy as np
import onnxruntime
from tokenizers import Tokenizer

from baselines.opsmem.cmr import PAPER_SIGNAL_THRESHOLD, SIGNAL_THRESHOLD, Embed
from baselines.opsmem.ltm import LongTermMemory

MODEL_DIR = Path("/opt/opsmem/bge-small-en-v1.5")
"""Where the image keeps `model.onnx` and `tokenizer.json`."""

MAX_TOKENS = 512
BATCH = 16
"""Upstream's batch size."""


def load(directory: Path = MODEL_DIR) -> Embed:
    """Load the model once and return the function that embeds with it."""
    tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=MAX_TOKENS)
    tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")
    session = onnxruntime.InferenceSession(str(directory / "model.onnx"), providers=["CPUExecutionProvider"])
    wanted = {node.name for node in session.get_inputs()}

    def embed(texts: Sequence[str]) -> list[list[float]]:
        rows: list[list[float]] = []
        for start in range(0, len(texts), BATCH):
            encoded = tokenizer.encode_batch(list(texts[start : start + BATCH]))
            feed = {
                "input_ids": np.array([one.ids for one in encoded], dtype=np.int64),
                "attention_mask": np.array([one.attention_mask for one in encoded], dtype=np.int64),
                "token_type_ids": np.array([one.type_ids for one in encoded], dtype=np.int64),
            }
            hidden = session.run(None, {name: value for name, value in feed.items() if name in wanted})[0]
            cls = hidden[:, 0, :]
            rows.extend((cls / np.linalg.norm(cls, axis=1, keepdims=True)).tolist())
        return rows

    return embed


def main(argv: list[str]) -> int:
    signals = sorted({signal for pattern in LongTermMemory.load(Path(argv[0])).patterns for signal in pattern.signals})
    if len(signals) < 2:
        print(f"{len(signals)} pattern signal(s): there is no pair to measure")
        return 0
    vectors = np.array(load()(signals))
    pairs = np.array([float(vectors[a] @ vectors[b]) for a, b in combinations(range(len(signals)), 2)])
    print(f"{len(signals)} signals, {len(pairs)} pairs, cosine similarity under bge-small-en-v1.5")
    for quantile in (0.0, 0.25, 0.5, 0.75, 0.9, 0.95, 0.99, 1.0):
        print(f"  q{quantile:<4} {np.quantile(pairs, quantile):.3f}")
    for threshold in (PAPER_SIGNAL_THRESHOLD, SIGNAL_THRESHOLD):
        print(f"  share of pairs at or above {threshold}: {float((pairs >= threshold).mean()):.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
