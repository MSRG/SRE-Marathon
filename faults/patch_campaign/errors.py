"""Failures raised by the patch-campaign spike."""


class CampaignError(RuntimeError):
    """Base for every patch-campaign failure."""


class CatalogError(CampaignError):
    """A patch could not be resolved from the problems tree."""


class BuildError(CampaignError):
    """A patch failed to apply, or its image failed to build or verify."""


class CampaignRunningError(CampaignError):
    """Another campaign holds the lock; starting a second would interleave both runs."""
