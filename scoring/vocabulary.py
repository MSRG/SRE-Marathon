"""The seven root-cause categories, which are the benchmark's category vocabulary.

Every injected problem has exactly one root-cause category. This module is the single place those
seven names are written down. The ledger's category field, the agent-facing claim schema, and the
fault orchestrator's sampling weights all read them
from here, so the vocabulary cannot drift between the thing that injects a fault and the thing that
scores the answer.

Adding, removing, or renaming a category changes what a published score means.

This module imports nothing but `typing`, so every subsystem can depend on it without pulling the
scorer's other machinery along.
"""

from typing import Literal, get_args

CategorySlug = Literal[
    "code-bug",
    "dependency",
    "infrastructure",
    "deployment",
    "configuration",
    "db-network",
    "auth",
]
"""The category of a problem, as the ledger records it and the agent claims it."""

CATEGORIES: tuple[str, ...] = get_args(CategorySlug)
"""The same seven names as a runtime tuple, for schema enums and validation messages."""

CATEGORY_GLOSS: dict[str, str] = {
    "code-bug": "a defect in application source, such as a null dereference or an off-by-one",
    "dependency": "a downstream or third-party service failing or slowing",
    "infrastructure": "the node, disk, or network substrate beneath the application",
    "deployment": "a rollout that shipped the wrong thing, such as a bad image tag or replica count",
    "configuration": "a wrong configuration value, such as a pool size, endpoint, or timeout",
    "db-network": "the database, or the network between services, such as replication lag",
    "auth": "credentials, certificates, or access rules",
}
"""One plain sentence per category, shown to the agent.

The glosses make the vocabulary usable by a caller and carry no scoring weight of their own.
"""
