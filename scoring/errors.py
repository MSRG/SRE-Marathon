"""Exception hierarchy for the scorer.

Every failure names the file and, where the input is line-oriented, the line. A scorer that
guesses past malformed input is worse than one that stops, because its numbers still look
plausible.
"""


class ScoringError(Exception):
    """Base for everything this package raises."""


class BundleError(ScoringError):
    """A run bundle is missing, malformed, or violates an invariant."""


class SchemaVersionError(BundleError):
    """The bundle declares a schema version this scorer does not implement."""


class SealError(BundleError):
    """The bundle's recorded content hashes do not match its files."""


class SeriesFormatError(BundleError):
    """A scored metric series is outside the OpenMetrics subset we accept."""


class ReleaseError(ScoringError):
    """The release directory is missing, malformed, or does not match the bundle's pin."""
