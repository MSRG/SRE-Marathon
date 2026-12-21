# ORBIT Schema Guide

The ORBIT schemas describe the complete data flow of one runtime tick:

```text
TickInput
   ↓
OrbitState ── contains ──▶ AgendaTask + Incident
   ↓
ToolDecision / FinishDecision
   ↓
TickResult
```

| Schema | Intent | Main contents | Lifecycle |
|---|---|---|---|
| `TickInput` | Represents the external input delivered to one tick. | Tick ID, occurrence time, new alerts, and customer reports. | Created once for every tick. |
| `AgendaTask` | Represents one unit of work ORBIT may perform. | Task type, goal, priority, status, related incident, originating tick, and attempt count. | Persisted across ticks until completed or deliberately abandoned. |
| `Incident` | Represents a problem under investigation, mitigation, or validation. | Attributed signals, location, fault family, implicated change, causal path, remediation program, and validation state. | Created when a problem is engaged and retained until it is resolved and closed. |
| `ToolDecision` | Represents the model's decision to make one tool call. | Tool name, arguments, task and incident references, expected effect, and optional follow-up validation. | Created for each model-selected tool invocation. |
| `FinishDecision` | Represents the model's decision to end the current wake. | Finish reason, one of ORBIT's three endings, successor agenda, mapping, and RCA claims. | Created when a wake yields. |
| `OrbitState` | Represents all durable state required to resume ORBIT safely. | State revision, last tick, quiet-tick count, agenda, incidents, pending validations, and the latest complete scored mapping. | Persisted across ticks in `checkpoint.json`. |
| `TickResult` | Represents ORBIT's private summary of one tick. | Tick status, mapping, claims, remaining agenda, and budget summary. | Produced once when a tick ends; not read by scoring. |

## Questions answered by each schema

| Schema | Question |
|---|---|
| `TickInput` | What happened since ORBIT last woke up? |
| `AgendaTask` | What work should ORBIT perform next? |
| `Incident` | What problem is active, and what evidence and actions are associated with it? |
| `ToolDecision` | Which tool should be called now, why, and how should its effect be checked? |
| `FinishDecision` | Why can this wake end, and what work and conclusions must survive it? |
| `OrbitState` | What must be restored if the process restarts now? |
| `TickResult` | What did ORBIT privately summarize for this tick? |

## Important distinctions

- An `AgendaTask` is work, not necessarily an incident. A proactive health patrol can exist without an associated incident.
- An `Incident` is a durable case representing a suspected or confirmed system problem.
- `OrbitState` is the internal recovery representation and is the authoritative content of `checkpoint.json`.
- `OrbitState.scored_mapping` preserves the latest complete model-published mapping so the mechanical publishing floor cannot replace it with a weaker default.
- `TickResult` is a private diagnostic result. Scored mapping, RCA, and status are published only through the harness `incident_report` tool.
- `ToolDecision` and `FinishDecision` are mutually exclusive model decisions: the model either requests another tool call or ends the current wake.
- `agenda.json` and `incidents.json` are inspectable projections. `checkpoint.json` remains the sole source of truth for recovery.
- The harness creates the run-long directory named by `MARATHON_WORKSPACE`; ORBIT has no local fallback and cannot write a path that resolves outside it. Its checkpoint, projections, ledger, events, and `memory/` stores all use the shared durable workspace layer.
