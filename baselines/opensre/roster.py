"""The harness roster as OpenSRE tools: names, schemas and tiers, read off the wire."""

from collections.abc import Iterable
from dataclasses import dataclass

from baselines.common.tools import MUTATING_TIERS
from baselines.common.xtrack import ContractError

TIER_LEVEL = {"read": "read_only", "claim": "none", "guarded": "mutating", "act": "mutating"}
"""The guard's tier as OpenSRE's side-effect level."""


@dataclass(frozen=True)
class ToolSpec:
    """One roster entry as OpenSRE will be told about it."""

    name: str
    description: str
    input_schema: dict
    tier: str

    @property
    def side_effect_level(self) -> str:
        return TIER_LEVEL[self.tier]

    @property
    def mutating(self) -> bool:
        return self.tier in MUTATING_TIERS

    @property
    def parallel_safe(self) -> bool:
        """Reads may run side by side."""
        return self.tier == "read"


def specs(http_roster: list[dict], mcp_names: Iterable[str]) -> list[ToolSpec]:
    """One spec per roster entry."""
    published = {str(tool["name"]) for tool in http_roster}
    reachable = set(mcp_names)
    if published != reachable:
        raise ContractError(
            f"the tool surfaces disagree: HTTP-only {sorted(published - reachable)}, MCP-only {sorted(reachable - published)}"
        )
    result = []
    for tool in http_roster:
        tier = tool.get("tier")
        if tier not in TIER_LEVEL:
            raise ContractError(f"tool {tool['name']!r} has an unknown tier {tier!r}")
        result.append(
            ToolSpec(
                name=str(tool["name"]),
                description=str(tool.get("description", "")),
                input_schema=dict(tool.get("input_schema") or {"type": "object"}),
                tier=tier,
            )
        )
    return result
