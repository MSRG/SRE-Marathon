"""Stage 3 — aggregation.

Every statistic the paper prints is computed here, from stage-2 ``metrics.json`` documents and
nothing else. The stage reads no bundle, no cluster, and no release directory: a metrics document
already carries the five version axes that say what it may be compared with.
"""

AGGREGATOR_VERSION = "0.8.0"
"""Bumped whenever an aggregated number could move. Echoed into every emitted document.

One score, the stage-depth Marathon Score, ranks the leaderboard, with its stage rates beside it.
``degradation.ratio`` is averaged only over runs the degradation table marks comparable, and each
degradation row carries ``degradation_level``. Ablation deltas are paired on seed, so a cell whose
seeds do not match its control has no rankable delta.
"""
