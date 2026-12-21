"""What can go wrong inside the OpsMem row, as types a caller can tell apart."""


class OpsMemError(Exception):
    """Base for every failure this row raises itself."""


class UnusableAnswer(OpsMemError):
    """The model answered, and the answer cannot be used: not JSON, or not the shape a step needs."""


class InvalidMemory(OpsMemError):
    """A long-term memory, on disk or about to be, breaks the store's own rules."""


class ModelUnreachable(OpsMemError):
    """The proxy refused the call or could not be reached: a spent budget, or a lost connection."""


class PlaceholderSeed(OpsMemError):
    """A run that pays for a model was started on the seed that stands in until the paid pass is run."""


class EmbedderFailed(OpsMemError):
    """The embedding stack raised."""
