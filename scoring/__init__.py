"""The offline scorer: a run bundle in, ``metrics.json`` out."""

SCORER_VERSION = "1.1.0"
"""The scorer after the attribution fixes. 1.0.0 is the paper scorer."""

# Bundle schema versions this scorer understands. A manifest pinning anything else is refused.
SUPPORTED_BUNDLE_SCHEMAS = frozenset({"1"})
