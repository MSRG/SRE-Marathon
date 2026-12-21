"""Runbook's rulebook: the alert-name to scripted-action table that stands in for a diagnosis."""

from dataclasses import dataclass

RESTART = "restart_pod"
ROLLBACK = "rollback"
SCALE_UP = "scale_deployment"


@dataclass(frozen=True)
class Play:
    """What the runbook does about one alert family: a repair action and the category it blames."""

    action: str
    category: str


RULEBOOK: dict[str, Play] = {
    # Every rule in the frozen pack, in priority order: when several fire on one incident, the first match wins.
    "DeploymentNotReady": Play(SCALE_UP, "deployment"),
    "DeploymentReplicasUnavailable": Play(SCALE_UP, "deployment"),
    "DeploymentGenerationMismatch": Play(ROLLBACK, "deployment"),
    "ContainerOOMKilled": Play(RESTART, "code-bug"),
    "PodStatusError": Play(RESTART, "code-bug"),
    "PodNotReady": Play(RESTART, "code-bug"),
    "FailedPodsDetected": Play(RESTART, "code-bug"),
    "PodContainerRestarting": Play(RESTART, "code-bug"),
    "PodSchedulingFailure": Play(RESTART, "infrastructure"),
    "PendingPodsDetected": Play(SCALE_UP, "infrastructure"),
    "MessageConsumerLag": Play(SCALE_UP, "infrastructure"),
    "AstronomyShopTelemetryDown": Play(RESTART, "infrastructure"),
    # Golden-signal alerts on the request path: the reflex is to undo the last change, because an error or latency spike with no crash is most often a rollout that shipped the wrong thing.
    "HighRequestErrorRate": Play(ROLLBACK, "code-bug"),
    "EndpointErrorRate": Play(ROLLBACK, "code-bug"),
    "EndpointErrorRateSensitive": Play(ROLLBACK, "code-bug"),
    "HighRequestLatency": Play(ROLLBACK, "configuration"),
    "ServiceLatencyElevated": Play(ROLLBACK, "configuration"),
    # Load and capacity: add replicas.
    "HighRequestRate": Play(SCALE_UP, "infrastructure"),
}
"""The whole frozen rule pack — `envs/telemetry/values-prometheus.yaml`, `telemetry-catalog-2026-09` — and nothing that is not in it."""

DEFAULT_PLAY = Play(RESTART, "infrastructure")
"""What an unrecognised alert gets: a restart, the least destructive action, and the category a bare 'something is unhealthy' most often turns out to be when nothing more specific is known."""

# Reading a workload's name out of an alert's labels is shared with RAG, so it lives in `baselines.common.contract` (workload_of) rather than being copied here.

SCALE_UP_REPLICAS = 2
"""What 'scale up' means with no knowledge of the original replica count: enough to clear a zero-replica deployment and carry a little load, which is all a table can commit to."""


APPLICATION_PREFIXES = ("OB", "TT")
"""The prefix Online Boutique's and Train Ticket's packs (`envs/apps/*/values-prometheus-alerts.yaml`) put on each core rule they mirror for their own namespace."""


def core_rule(rule_id: str) -> str:
    """The core pack's name for a rule: an application prefix comes off when what remains is in the table."""
    for prefix in APPLICATION_PREFIXES:
        if rule_id.startswith(prefix) and rule_id[len(prefix) :] in RULEBOOK:
            return rule_id[len(prefix) :]
    return rule_id


def play_for(rule_id: str) -> Play:
    """The scripted response to one alert rule, or the default for a rule the table does not know."""
    return RULEBOOK.get(core_rule(rule_id), DEFAULT_PLAY)


def play_for_rules(rule_ids: set[str]) -> Play:
    """The one play for an incident whose alerts fired several rules, most specific rule winning."""
    core = {core_rule(rule) for rule in rule_ids}
    for rule, play in RULEBOOK.items():
        if rule in core:
            return play
    return DEFAULT_PLAY
