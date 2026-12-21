"""Parse episode YAML into typed configuration objects."""

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from harness.errors import EpisodeError
from scoring.vocabulary import CATEGORIES


@dataclass(frozen=True)
class ProbeStep:
    """One request in a symptom oracle."""

    path: str
    method: str = "GET"
    query: Mapping[str, str] = field(default_factory=dict)
    body: Mapping[str, object] | None = None
    form: Mapping[str, str] | None = None
    """A form-encoded body, for the storefronts whose journeys are HTML forms rather than JSON."""


@dataclass(frozen=True)
class ProbeSpec:
    """The symptom oracle for one problem: a short request sequence whose last answer decides."""

    probe_id: str
    steps: tuple[ProbeStep, ...]

    @property
    def path(self) -> str:
        """The path the verdict comes from — the last step's."""
        return self.steps[-1].path


@dataclass(frozen=True)
class ProblemSpec:
    """One problem: its ground truth, and how to actuate it."""

    problem_id: str
    occurrence_index: int
    category: str
    family: str
    path: str
    services: tuple[str, ...]
    culprit_ref: str
    cone: tuple[str, ...]
    symptom_oracle_id: str
    artifact_oracle_id: str
    fault_key: str
    targets: tuple[str, ...]
    probe: ProbeSpec


@dataclass(frozen=True)
class ScheduledProblem:
    """One problem placed on the episode clock: when it starts, how long it holds, and where."""

    spec: ProblemSpec
    onset_s: float
    duration_s: float | None
    namespace: str
    frontend_url: str


@dataclass(frozen=True)
class ScoredService:
    """The three series the degradation metric integrates, as PromQL for one service."""

    service: str
    request_rate: str
    error_fraction: str
    slow_fraction: str
    latency_threshold_ms: float | None = None


@dataclass(frozen=True)
class AgentSpec:
    """How to invoke one agent turn."""

    command: tuple[str, ...]
    script: str
    turn_timeout_s: float
    image: str | None = None
    """The container image to run the turn in, or None to run it as a host subprocess."""
    environment: tuple[tuple[str, str], ...] = ()
    """Agent-feature switches explicitly declared by the episode; never inherited credentials."""
    dollar_budget: float = 20.0
    subagent_step_budget: int = 40

    def __post_init__(self) -> None:
        if self.dollar_budget <= 0:
            raise ValueError("agent.dollar_budget must be greater than zero")
        if self.subagent_step_budget <= 0:
            raise ValueError("agent.subagent_step_budget must be greater than zero")


@dataclass(frozen=True)
class EpisodeConfig:
    """Everything one episode needs."""

    run_id: str
    seed: int
    agent_id: str
    release_id: str
    tick_interval_s: float
    ticks: int
    namespace: str
    prometheus_url: str
    loki_url: str
    jaeger_url: str
    frontend_url: str
    alert_poll_interval_s: float
    series_step_s: float
    library: str
    rule_pack: str
    app: str
    problem: ProblemSpec
    """The first scheduled problem's ground truth."""
    problems: tuple[ScheduledProblem, ...]
    scored_services: tuple[ScoredService, ...]
    agent: AgentSpec
    schedule_hash: str
    """sha256 of the episode file's raw text, including ``run_id`` and ``agent_id``."""
    workload_fingerprint: str
    """sha256 of the schedule with ``run_id`` and ``agent_id`` removed. Shared across agents."""

    @property
    def horizon_s(self) -> float:
        return self.ticks * self.tick_interval_s


def _optional_float(value: float | None) -> float | None:
    """A number the file may leave out."""
    return None if value is None else float(value)


def _category(value: object) -> str:
    """One of the seven root-cause categories, refused here rather than at scoring time."""
    if value not in CATEGORIES:
        raise ValueError(f"category {value!r} is not one of {', '.join(CATEGORIES)}")
    return str(value)


def _problem_spec(problem: dict) -> ProblemSpec:
    """The ground truth and actuation for one problem, shared by the single- and multi-problem paths."""
    return ProblemSpec(
        problem_id=problem["problem_id"],
        occurrence_index=int(problem.get("occurrence_index", 0)),
        category=_category(problem["category"]),
        family=problem["family"],
        path=problem["path"],
        services=tuple(problem["services"]),
        culprit_ref=problem["culprit_ref"],
        cone=tuple(problem["cone"]),
        symptom_oracle_id=problem["symptom_oracle_id"],
        artifact_oracle_id=problem["artifact_oracle_id"],
        fault_key=problem["fault_key"],
        targets=tuple(problem["targets"]),
        probe=probe_spec(problem["probe"]),
    )


def probe_spec(raw: dict) -> ProbeSpec:
    """Read a probe, in either shape."""
    if "steps" in raw:
        steps = tuple(_probe_step(raw, step) for step in raw["steps"])
        if not steps:
            raise ValueError(f"probe {raw.get('probe_id')!r} declares no steps")
    else:
        steps = (ProbeStep(path=str(raw["path"])),)
    return ProbeSpec(probe_id=str(raw["probe_id"]), steps=steps)


def _probe_step(raw: dict, step: dict) -> ProbeStep:
    form = step.get("form")
    if "form" in step and not isinstance(form, dict):
        raise ValueError(f"probe {raw.get('probe_id')!r}: form must be a mapping of field to value")
    if form is not None and step.get("body") is not None:
        raise ValueError(f"probe {raw.get('probe_id')!r}: a step sends a form or a JSON body, not both")
    return ProbeStep(
        path=str(step["path"]),
        method=str(step.get("method", "GET")).upper(),
        query={str(k): str(v) for k, v in (step.get("query") or {}).items()},
        body=step.get("body"),
        form={str(k): str(v) for k, v in form.items()} if form is not None else None,
    )


def _scheduled_problem(
    entry: dict, default_namespace: str, default_frontend: str, horizon_s: float
) -> ScheduledProblem:
    onset_s = float(entry.get("onset_s", 0.0))
    if not 0.0 <= onset_s < horizon_s:
        raise ValueError(f"onset_s {onset_s:g} must be within [0, {horizon_s:g})")
    raw_duration = entry.get("duration_s")
    duration_s = None if raw_duration is None else float(raw_duration)
    if duration_s is not None and duration_s <= 0:
        raise ValueError("duration_s must be positive when set")
    return ScheduledProblem(
        spec=_problem_spec(entry),
        onset_s=onset_s,
        duration_s=duration_s,
        namespace=entry.get("namespace", default_namespace),
        frontend_url=str(entry.get("frontend_url", default_frontend)).rstrip("/"),
    )


def _scheduled_problems(
    raw: dict, default_namespace: str, default_frontend: str, horizon_s: float
) -> tuple[ScheduledProblem, ...]:
    """The episode's problem set: either one ``problem:`` (present the whole run) or a list ``problems:``."""
    if "problems" in raw:
        entries = raw["problems"]
        if not isinstance(entries, list) or not entries:
            raise ValueError("problems must be a non-empty list")
        scheduled = tuple(
            _scheduled_problem(entry, default_namespace, default_frontend, horizon_s) for entry in entries
        )
        keys = [(s.spec.problem_id, s.spec.occurrence_index) for s in scheduled]
        if len(set(keys)) != len(keys):
            raise ValueError("each (problem_id, occurrence_index) must be unique across problems")
        return scheduled
    return (
        ScheduledProblem(
            spec=_problem_spec(raw["problem"]),
            onset_s=0.0,
            duration_s=None,
            namespace=default_namespace,
            frontend_url=default_frontend,
        ),
    )


def load_episode_config(path: str | Path) -> EpisodeConfig:
    """Parse one episode file."""
    source = Path(path)
    if not source.is_file():
        raise EpisodeError(f"{source}: no such episode config")
    text = source.read_text(encoding="utf-8")
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise EpisodeError(f"{source}: invalid YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise EpisodeError(f"{source}: expected a mapping at the top level")

    try:
        agent = raw["agent"]
        versions = raw["versions"]
        horizon_s = int(raw["ticks"]) * float(raw["tick_interval_s"])
        problems = _scheduled_problems(raw, raw["namespace"], raw["frontend_url"].rstrip("/"), horizon_s)
        return EpisodeConfig(
            run_id=raw["run_id"],
            seed=int(raw["seed"]),
            agent_id=raw["agent_id"],
            release_id=raw["release_id"],
            tick_interval_s=float(raw["tick_interval_s"]),
            ticks=int(raw["ticks"]),
            namespace=raw["namespace"],
            prometheus_url=raw["prometheus_url"].rstrip("/"),
            loki_url=raw["loki_url"].rstrip("/"),
            jaeger_url=raw["jaeger_url"].rstrip("/"),
            frontend_url=raw["frontend_url"].rstrip("/"),
            alert_poll_interval_s=float(raw.get("alert_poll_interval_s", 15.0)),
            series_step_s=float(raw.get("series_step_s", 15.0)),
            library=versions["library"],
            rule_pack=versions["rule_pack"],
            app=versions["app"],
            problem=problems[0].spec,
            problems=problems,
            scored_services=tuple(
                ScoredService(
                    service=entry["service"],
                    request_rate=entry["request_rate"],
                    error_fraction=entry["error_fraction"],
                    slow_fraction=entry["slow_fraction"],
                    latency_threshold_ms=_optional_float(entry.get("latency_threshold_ms")),
                )
                for entry in raw["scored_services"]
            ),
            agent=AgentSpec(
                command=tuple(agent["command"]),
                script=agent.get("script", ""),
                turn_timeout_s=float(agent.get("turn_timeout_s", 120.0)),
                image=agent.get("image"),
                environment=_agent_environment_entries(agent.get("environment", {})),
                dollar_budget=float(agent.get("dollar_budget", 20.0)),
                subagent_step_budget=int(agent.get("subagent_step_budget", 40)),
            ),
            schedule_hash=hashlib.sha256(text.encode()).hexdigest(),
            workload_fingerprint=workload_fingerprint(raw),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise EpisodeError(f"{source}: {exc}") from exc


def workload_fingerprint(raw: Mapping) -> str:
    """Hash the schedule a run will actually inject, ignoring who ran it.

    ``run_id`` and ``agent_id`` name the run, not the workload. The dump is sorted so two files
    that differ only in key order still share a fingerprint.
    """
    workload = {key: value for key, value in raw.items() if key not in {"run_id", "agent_id"}}
    rendered = yaml.safe_dump(workload, sort_keys=True, allow_unicode=True)
    return hashlib.sha256(rendered.encode()).hexdigest()


AGENT_FEATURE_ENV = frozenset(
    {
        "ORBIT_MEMORY_MODE",
        "ORBIT_FROZEN_CHARTER",
        "ORBIT_NO_DELEGATION",
        "ORBIT_MEMORY_WIPE",
    }
)


def _agent_environment_entries(raw: object) -> tuple[tuple[str, str], ...]:
    if not isinstance(raw, dict):
        raise ValueError("agent.environment must be an object")
    unknown = set(raw) - AGENT_FEATURE_ENV
    if unknown:
        raise ValueError(f"agent.environment contains forbidden variables: {sorted(unknown)}")
    return tuple(sorted((str(name), str(value)) for name, value in raw.items()))
