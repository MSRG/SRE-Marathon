"""Exception hierarchy for the aggregation stage.

An aggregator that guesses past an inconsistent input set is worse than one that stops: its
tables still look like results.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from analysis.inputs import ExcludedRun


class AnalysisError(Exception):
    """Base for everything this package raises."""


class InputError(AnalysisError):
    """A metrics document or run index is missing, malformed, or incomplete."""


class VersionAxisError(AnalysisError):
    """The input set spans version axes that may not be compared."""


class CellError(AnalysisError):
    """A cell's runs are inconsistent — a repeated seed, or a control that was never loaded."""


class NothingToAggregate(InputError):
    """Every run given was excluded. Carries the exclusions so the caller can still report them."""

    def __init__(self, excluded: tuple[ExcludedRun, ...]) -> None:
        super().__init__(f"every one of the {len(excluded)} runs given was excluded; there is nothing to aggregate")
        self.excluded = excluded
