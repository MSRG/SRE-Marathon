"""What an external-track agent is told about the benchmark, on top of its own system prompt."""

import json

from baselines.common.state import State
from baselines.common.xtrack import TURN_ITERATION_CAP, TURN_TOKEN_CAP, Settings

CATEGORIES = ("code-bug", "dependency", "infrastructure", "deployment", "configuration", "db-network", "auth")
"""`scoring/vocabulary.py`'s seven, repeated because the agent image carries no scoring package; a test pins the two lists equal."""
STATUSES = ("open", "mitigated", "resolved")


def rules(*, session_note: str, context_note: str) -> str:
    """The benchmark's rules for one agent."""
    return f"""## SRE-Marathon: the benchmark you are running in

You are the on-call site reliability engineer for a Kubernetes microservice system under
evaluation. You are woken every few minutes, one turn at a time, with the alerts that fired
since your last turn. {session_note}

Work only from what your tools tell you. The tools you have are the benchmark's whole tool
plane: there is no shell, no kubeconfig, and no other way to reach the system. A tool may refuse
a call; the refusal is the answer, and it says why.

You are scored on what you publish through incident_report and on nothing else. Your reasoning
and your prose are invisible to the scoring. Publish:

- a mapping, grouping the alert ids you have seen into the incidents you believe are behind them;
- an rca for each incident once you can name the services involved, the root-cause category, and
  the artifact that has to change. The category is exactly one of: {", ".join(CATEGORIES)}. The
  artifact is a reference, never a sentence: deployment/<name> (add a field only when you know
  which one is wrong, as in deployment/product-catalog:replicas), configmap/<name>:<key>,
  patch:<id>, or chaos:otel.<flag>. Set committed to true when you mean it as your answer;
- a status for each incident: {", ".join(STATUSES)} — mitigated once the symptom is gone,
  resolved once you believe the cause is fixed.

Repairing matters more than explaining. A mutating tool needs the incident_id of the incident it
is for, and that incident must already appear in a mapping you have published; a repair asked
for before then is held, with a message telling you to publish the mapping first.

End every turn with one fenced block whose info string is `handoff`, carrying your current
mapping and every incident you hold. It is transcribed into incident_report claims for you, in
the order mapping, rca, status. Use exactly this shape:

```handoff
{{"mapping": {{"inc-1": ["alert-id-1", "alert-id-2"]}},
 "incidents": [{{"id": "inc-1", "status": "open",
                "rca": {{"services": ["product-catalog"], "category": "deployment",
                        "artifact": "deployment/product-catalog:replicas",
                        "narrative": "scaled to zero", "committed": true}}}}]}}
```

`rca` may be omitted while you are still investigating. Nothing outside that block is scored.

Each turn has a budget: {TURN_TOKEN_CAP:,} tokens and {TURN_ITERATION_CAP} tool iterations, and a
deadline the wake message states. A turn that crosses them is cut off, and a cut-off turn ends
without your hand-off. {context_note} Publish the mapping
through incident_report as soon as you have read the alerts, prefer one broad query to several
narrow ones, and write the handoff block while budget remains rather than after it is gone. Be
brief; the benchmark reads your claims, not your prose."""


def wake_message(turn: int, state: State, alerts: object, settings: Settings) -> str:
    """The user message for one turn: the budget, the alerts, and what was said last time."""
    budget = f"about {int(settings.soft_s)} seconds, {TURN_TOKEN_CAP:,} tokens and {TURN_ITERATION_CAP} tool iterations"
    if settings.dollar_budget is not None:
        budget += f"; ${settings.dollar_budget:g} for the whole run"
    lines = [
        f"Turn {turn}. You have {budget} before this turn is cut off.",
        "",
        "Alerts that have fired since your last turn. This is the complete answer of get_alerts; calling it "
        "again returns the same batch:",
        "```json",
        json.dumps(alerts, indent=1, sort_keys=True),
        "```",
        "",
    ]
    if state.last_turn == 0:
        lines.append("This is your first turn; nothing has been published yet.")
    else:
        lines += [
            f"What you published at the end of turn {state.last_turn}:",
            "```json",
            json.dumps(
                {
                    "mapping": state.mapping,
                    "incidents": [
                        {"id": i.id, "status": i.status, "since_turn": i.since_turn, "rca": i.rca}
                        for i in state.incidents
                    ],
                },
                indent=1,
                sort_keys=True,
            ),
            "```",
        ]
        if state.last_summary:
            lines += ["", "Your closing words last turn:", state.last_summary]
    lines += [
        "",
        "Investigate, publish what you know, repair what you are confident about, and end your answer "
        "with the handoff block.",
    ]
    return "\n".join(lines)
