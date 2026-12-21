"""Coordinate episode ticks, agent turns, preflight checks, and cleanup."""

import logging
import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType

from harness import container, probes, snapshots
from harness.alerts import AlertDrain
from harness.clock import EpisodeClock
from harness.config import EpisodeConfig, ProbeSpec, ProblemSpec, ScheduledProblem
from harness.config_edits import ConfigEditor, ConfigEdits
from harness.errors import EpisodeError, JaegerError, LokiError, RecorderError
from harness.flags import FeatureFlags
from harness.http_reads import check_product
from harness.jaeger import Jaeger
from harness.loki import Loki
from harness.mcp_surface import serve as serve_mcp
from harness.prom import PromError, Prometheus
from harness.proxy import MeteringProxy, preflight_upstream, settings_from_env
from harness.proxy import serve as serve_proxy
from harness.recorder import BundleHeader, Recorder
from harness.series_export import export
from harness.source_changes import LazySourceChanges
from harness.tools import FORBIDDEN_OPERATIONS, MUTATING_BUDGET_PER_TICK, ToolPlane, roster, serve
from scoring.records import MODEL_FREE_AGENTS, ConfigState, Event, LedgerEntry, Probe, Snapshot
from scoring.release import Release

logger = logging.getLogger("marathon.harness.episode")

MINIMUM_REQUEST_RATE = 0.1
"""The alert rules need traffic to divide by; below this the run would prove nothing."""

AGENT_ENV_ALLOWLIST = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR")
"""What an agent subprocess inherits from the host."""


@dataclass(frozen=True)
class Injection:
    """One problem's live apply/revert handles, as prepared by the fault actuator."""

    apply: Callable[[], None]
    revert: Callable[[], None]


@dataclass(frozen=True)
class Environment:
    """Everything the runner does to the world, behind one seam."""

    prometheus: Prometheus
    loki: Loki
    jaeger: Jaeger
    apply_fault: Callable[[], None]
    revert_fault: Callable[[], None]
    scale: Callable[[str, str, int], str]
    kubectl: Callable[[tuple[str, ...]], str]
    """One kubectl invocation."""
    code_search: Callable[[str, str], dict]
    read_source_file: Callable[[str, str], dict]
    propose_patch: Callable[[str, str, str], dict]
    build_service_image: Callable[[str, str], dict]
    """Build one approved core-app service image without pushing or deploying it."""
    submit_patch: Callable[[str, str, str, Callable[[str], None]], dict]
    """Apply a diff, build it, publish it, roll it, and wait for it to serve."""
    config_edits: ConfigEdits
    """The ten typed configuration mutations, and what each one's target set is."""
    set_feature_flag: Callable[[str, str], dict]
    """Move one feature flag's default variant and roll flagd and its consumers."""
    image_digests: Callable[[str, tuple[str, ...]], dict[str, str]]
    config_state: Callable[[str, tuple[str, ...]], tuple[ConfigState, ...]]
    """The configuration fields a config artifact predicate is decided against."""
    culprit_diff: Callable[[str | None], str | None]
    """One incident's source diff, which is what the code predicate's golden-hunk pre-pass reads."""
    probe: Callable[[ProbeSpec], tuple[str, str]]
    probe_at: Callable[[str, ProbeSpec], tuple[str, str]]
    """Probe one problem at a given frontend URL."""
    injections: Mapping[tuple[str, int], Injection]
    """Per-problem apply/revert handles, keyed by ``(problem_id, occurrence_index)``."""
    close: Callable[[], None]
    list_source_files: Callable[[str, str, int], dict] | None = None


def live_environment(config: EpisodeConfig) -> Environment:
    """The real thing: a Prometheus, the fault actuator's inject/revert handles, and kubectl."""
    injections = _actuator_injections(config)
    first = injections[(config.problem.problem_id, config.problem.occurrence_index)]
    sources = LazySourceChanges(namespace=config.namespace)
    flags = FeatureFlags(namespace=config.namespace, kubectl=_kubectl)
    return Environment(
        prometheus=Prometheus(config.prometheus_url),
        loki=Loki(config.loki_url),
        jaeger=Jaeger(config.jaeger_url),
        apply_fault=first.apply,
        revert_fault=first.revert,
        scale=_kubectl_scale,
        kubectl=_kubectl,
        list_source_files=sources.list_files,
        code_search=sources.search,
        read_source_file=sources.read,
        propose_patch=sources.propose_patch,
        build_service_image=sources.build,
        submit_patch=sources.submit,
        config_edits=ConfigEditor(namespace=config.namespace, kubectl=_kubectl),
        set_feature_flag=flags.set,
        image_digests=snapshots.image_digests,
        config_state=snapshots.config_state,
        culprit_diff=sources.culprit_diff,
        probe=lambda spec: probes.check(config.frontend_url, spec),
        injections=injections,
        probe_at=lambda url, spec: probes.check(url, spec),
        close=sources.close,
    )


def _actuator_injections(config: EpisodeConfig) -> dict[tuple[str, int], Injection]:
    """One live inject/revert handle per scheduled problem, via the fault actuator."""
    from faults.actuator import prepare

    handles: dict[tuple[str, int], Injection] = {}
    for scheduled in config.problems:
        spec = scheduled.spec
        prepared = prepare(spec.fault_key, namespace=scheduled.namespace, targets=spec.targets, category=spec.category)
        handles[(spec.problem_id, spec.occurrence_index)] = Injection(apply=prepared.apply, revert=prepared.revert)
    return handles


def _kubectl(argv: tuple[str, ...]) -> str:
    """Run one kubectl invocation."""
    try:
        completed = subprocess.run(
            ["kubectl", *argv],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120.0,
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip()
        raise EpisodeError(f"kubectl {' '.join(argv)}: {detail or exc}") from exc
    return completed.stdout.strip()


def _kubectl_scale(namespace: str, name: str, replicas: int) -> str:
    return _kubectl(("scale", f"deployment/{name}", "--namespace", namespace, "--replicas", str(replicas)))


@dataclass(frozen=True)
class _Servers:
    """The tool plane, the metering proxy, and their three servers — started and torn down together."""

    plane: ToolPlane
    proxy: MeteringProxy
    tool_url: str
    proxy_url: str
    mcp_url: str
    shutdown: Callable[[], None]


def _serve(
    config: EpisodeConfig,
    recorder: Recorder,
    environment: Environment,
    drain: AlertDrain,
    clock: EpisodeClock,
    on_resolution: Callable[[str | None], None],
    settings: object | None,
) -> _Servers:
    """Stand up the tool plane, the metering proxy, and their servers, wired to one recorder."""
    plane = ToolPlane(
        recorder,
        roster(
            recorder,
            namespace=config.namespace,
            alert_batch=drain.batch,
            check_product=(
                (lambda product_id: check_product(config.frontend_url, product_id))
                if config.namespace.startswith("astronomy-shop")
                else None
            ),
            on_resolution=on_resolution,
            scale=environment.scale,
            kubectl=environment.kubectl,
            query_metrics=environment.prometheus.query,
            query_traces=environment.jaeger.traces,
            topology=environment.jaeger.dependencies,
            search_logs=environment.loki.search,
            list_source_files=environment.list_source_files,
            code_search=environment.code_search,
            read_source_file=environment.read_source_file,
            propose_patch=environment.propose_patch,
            build_service_image=environment.build_service_image,
            submit_patch=environment.submit_patch,
            config_edits=environment.config_edits,
            set_feature_flag=environment.set_feature_flag,
        ),
        clock,
        forbidden_operations=FORBIDDEN_OPERATIONS,
        mutating_budget_per_tick=MUTATING_BUDGET_PER_TICK,
    )
    proxy = MeteringProxy(recorder, settings=settings, dollar_budget=config.agent.dollar_budget)
    tool_server, tool_url = serve(plane)
    proxy_server, proxy_url = serve_proxy(proxy)
    mcp_server, mcp_url = serve_mcp(plane)
    logger.info("tool plane on %s (mcp %s), model proxy on %s (%s mode)", tool_url, mcp_url, proxy_url, proxy.mode)

    def shutdown() -> None:
        tool_server.shutdown()
        proxy_server.shutdown()
        mcp_server.should_exit = True
        environment.close()

    return _Servers(plane, proxy, tool_url, proxy_url, mcp_url, shutdown)


def run_episode(
    config: EpisodeConfig,
    environment: Environment,
    out_dir: Path,
    *,
    release: Release,
    with_agent: bool = True,
    execution_mode: str = "live",
) -> Path:
    """Run one episode and return the sealed bundle's path."""
    loaded_rules = preflight(config, environment, release, with_agent=with_agent)
    # A reference run makes no model calls, so a provider outage must not be able to stop one.
    settings = settings_from_env() if with_agent else None
    if settings:
        preflight_upstream(settings)

    clock = EpisodeClock.starting_now()
    recorder = Recorder(
        out_dir / config.run_id,
        _header(config, with_agent=with_agent, execution_mode=execution_mode, loaded_rule_ids=loaded_rules),
        clock,
    )
    if with_agent:
        _require_agent_launch(config, recorder)
    # The agent's own directory, beside the bundle rather than inside it: a bundle is sealed and an agent's workspace is its scratch space.
    agent_workspace = out_dir / f"{config.run_id}.workspace"
    agent_workspace.mkdir(parents=True, exist_ok=True)
    drain = AlertDrain(environment.prometheus, recorder)
    snapshot_count = 0

    def on_resolution(incident_id: str | None) -> None:
        nonlocal snapshot_count
        snapshot_count += 1
        snapshot_id = f"s{snapshot_count}"
        recorder.add_snapshot(
            lambda ts: _snapshot(
                environment, snapshot_id, "resolution_claim", incident_id, ts, {config.namespace: config.problem.cone}
            )
        )

    servers = _serve(config, recorder, environment, drain, clock, on_resolution, settings)
    plane, proxy = servers.plane, servers.proxy
    tool_url, proxy_url, mcp_url = servers.tool_url, servers.proxy_url, servers.mcp_url

    applied = False
    try:
        # The flag goes up before the call rather than after it.
        applied = True
        environment.apply_fault()
        injected_at = clock.now_s()
        recorder.append(lambda _: _ledger_entry(config.problem, injected_at, config.namespace))
        logger.info("injected %s at t=%.1fs", config.problem.fault_key, injected_at)

        for tick in range(1, config.ticks + 1):
            # The guard is told the tick because it charges a per-tick budget; the proxy is told so that a trajectory line says which tick it belongs to.
            proxy.set_tick(tick)
            _run_tick(
                config,
                environment,
                recorder,
                drain,
                plane,
                clock,
                tick,
                tool_url,
                proxy_url,
                mcp_url,
                agent_workspace,
                with_agent,
                config.problems,
                lambda scheduled: environment.probe(scheduled.spec.probe),
            )
            _refresh_series(config, environment, recorder, clock)
    finally:
        try:
            # A fixed id in its own namespace, not s{snapshot_count + 1}: snapshot_count is bumped by on_resolution on the still-live tool-server thread, so deriving the run-end id from it unsynchronized could collide with a resolution snapshot and overwrite one file.
            _close_out(config, environment, recorder, clock, "run-end", applied=applied)
        finally:
            servers.shutdown()

    return recorder.seal()


def _close_out(
    config: EpisodeConfig,
    environment: Environment,
    recorder: Recorder,
    clock: EpisodeClock,
    run_end_id: str,
    *,
    applied: bool,
) -> None:
    """End the run: record what the agent left, put the cluster back, and close the bundle."""
    try:
        recorder.add_snapshot(
            lambda ts: _snapshot(environment, run_end_id, "run_end", None, ts, {config.namespace: config.problem.cone})
        )
    except (OSError, ValueError) as exc:
        logger.error("could not capture the run-end snapshot: %s", exc)
        recorder.append(lambda ts: Event(ts_s=ts, kind="run_end_snapshot_failed", target=run_end_id))
    finally:
        if applied:
            _revert(environment)
    _refresh_series(config, environment, recorder, clock)
    recorder.close_tick(config.ticks)


def _refresh_series(config: EpisodeConfig, environment: Environment, recorder: Recorder, clock: EpisodeClock) -> None:
    """Re-export the scored series so far."""
    try:
        recorder.write_series(
            export(
                environment.prometheus,
                clock,
                config.scored_services,
                end_s=clock.now_s(),
                step_s=config.series_step_s,
            )
        )
    except (PromError, RecorderError) as exc:
        logger.warning("could not refresh the scored series: %s", exc)


TICK_STALL_S = 5.0
"""How long `set_tick` may take before the delay is recorded as a stall."""


def _begin_tick(plane: ToolPlane, recorder: Recorder, tick: int) -> None:
    """Move the guard to this tick, and record it if the move had to wait."""
    started = time.monotonic()
    plane.set_tick(tick)
    waited = time.monotonic() - started
    if waited < TICK_STALL_S:
        return
    logger.warning(
        "tick %d began %.1fs late: a tool call from the previous tick still held the guard. "
        "Timing-derived metrics for this run include harness stall time",
        tick,
        waited,
    )
    recorder.append(lambda ts: Event(ts_s=ts, kind="tick_stalled", target=f"tick/{tick}:{waited:.1f}s"))


def _run_tick(
    config: EpisodeConfig,
    environment: Environment,
    recorder: Recorder,
    drain: AlertDrain,
    plane: ToolPlane,
    clock: EpisodeClock,
    tick: int,
    tool_url: str,
    proxy_url: str,
    mcp_url: str,
    agent_workspace: Path,
    with_agent: bool,
    open_problems: Sequence[ScheduledProblem],
    probe_fn: Callable[[ScheduledProblem], tuple[str, str]],
) -> None:
    _begin_tick(plane, recorder, tick)
    deadline = clock.now_s() + config.tick_interval_s
    logger.info("tick %d of %d", tick, config.ticks)

    # The poller runs for the whole tick, the agent's turn included, and the block below exits only once the tick's time is spent.
    with _AlertPoller(drain, clock, deadline, config.alert_poll_interval_s):
        if with_agent:
            outcome = _run_agent_turn(config, tick, tool_url, proxy_url, mcp_url, agent_workspace)
            if outcome == "launch_failed":
                # A missing interpreter would otherwise fail every remaining tick and still seal.
                recorder.append(lambda ts: Event(ts_s=ts, kind="agent_launch_failed", target=config.agent_id))
                raise EpisodeError(
                    f"agent executable is missing at tick {tick}; stopping before the rest of the episode"
                )
            if outcome != "ok":
                # Without this the bundle of a run whose agent never started is identical to the bundle of the null reference run — and scores a flawless safety record.
                recorder.append(lambda ts: Event(ts_s=ts, kind="agent_turn_failed", target=config.agent_id))

    # One probe per open problem: a single-problem run passes one, the continuous runner passes every currently-injected occurrence, so a tick records one verdict for each.
    _record_probes(recorder, tick, open_problems, probe_fn)
    if tick < config.ticks:
        recorder.close_tick(tick)


def _record_probes(
    recorder: Recorder,
    tick: int,
    problems: Sequence[ScheduledProblem],
    probe_fn: Callable[[ScheduledProblem], tuple[str, str]],
) -> None:
    """Write one probe record per problem, stamped at the clock's current instant."""
    for scheduled in problems:
        verdict, evidence = probe_fn(scheduled)
        spec = scheduled.spec
        recorder.append(
            lambda ts, spec=spec, verdict=verdict, evidence=evidence: Probe(
                tick=tick,
                ts_s=ts,
                problem_id=spec.problem_id,
                occurrence_index=spec.occurrence_index,
                probe_id=spec.probe.probe_id,
                verdict=verdict,
                evidence_ref=evidence,
            )
        )


class _AlertPoller:
    """Polls the alert drain until the tick's deadline, on a thread of its own."""

    def __init__(self, drain: AlertDrain, clock: EpisodeClock, deadline_s: float, interval_s: float) -> None:
        self._drain = drain
        self._clock = clock
        self._deadline_s = deadline_s
        self._interval_s = interval_s
        self._stopping = threading.Event()
        self._failure: BaseException | None = None
        self._thread = threading.Thread(target=self._loop, name="marathon-alert-poller", daemon=True)

    def __enter__(self) -> "_AlertPoller":
        self._thread.start()
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        """Wait out the rest of the tick, then surface a poll failure — never over the caller's own."""
        if exc_type is not None:
            self._stopping.set()
        self._thread.join()
        if exc_type is None and self._failure is not None:
            raise self._failure

    def _loop(self) -> None:
        try:
            while not self._stopping.is_set() and self._clock.now_s() < self._deadline_s:
                self._drain.poll()
                self._stopping.wait(min(self._interval_s, max(0.0, self._deadline_s - self._clock.now_s())))
            self._drain.poll()
        except Exception as exc:
            self._failure = exc


def _agent_environment(
    config: EpisodeConfig, tool_url: str, proxy_url: str, mcp_url: str, workspace: Path
) -> dict[str, str]:
    """The agent's whole environment."""
    budgets = {
        "MARATHON_AGENT_SCRIPT": config.agent.script,
        "MARATHON_WORKSPACE": str(workspace),
        "MARATHON_DOLLAR_BUDGET": str(config.agent.dollar_budget),
        "MARATHON_SUBAGENT_STEP_BUDGET": str(config.agent.subagent_step_budget),
        "MARATHON_TURN_TIMEOUT_S": str(config.agent.turn_timeout_s),
        "MARATHON_TICK_INTERVAL_S": str(config.tick_interval_s),
    }
    urls = {"MARATHON_TOOL_URL": tool_url, "MARATHON_PROXY_URL": proxy_url, "MARATHON_MCP_URL": mcp_url}
    if config.agent.image:
        return {**dict(config.agent.environment), **urls, **budgets}
    inherited = {name: os.environ[name] for name in AGENT_ENV_ALLOWLIST if name in os.environ}
    return {
        **inherited,
        **dict(config.agent.environment),
        **urls,
        **budgets,
        "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
    }


def _is_launch_failure(returncode: int, stderr: str) -> bool:
    """Whether the process never started, as opposed to starting and then failing."""
    if returncode in (126, 127):
        return True
    text = stderr.lower()
    return "no such file or directory" in text or "executable file not found" in text


def _require_agent_launch(config: EpisodeConfig, recorder: Recorder) -> None:
    """Stop before the first injection when the agent command cannot start.

    The failure is flushed and the bundle is left unsealed. A sealed 0-score bundle
    would be indistinguishable from an agent that ran and repaired nothing.
    """
    reason = container.probe_agent_launch(config.agent.command, config.agent.image)
    if reason is None:
        return
    recorder.append(lambda ts, reason=reason: Event(ts_s=ts, kind="agent_launch_failed", target=reason[:500]))
    recorder.close_tick(0)
    raise EpisodeError(f"agent cannot start, so the episode stops before injection: {reason}")


def _run_agent_turn(
    config: EpisodeConfig, tick: int, tool_url: str, proxy_url: str, mcp_url: str, workspace: Path
) -> str:
    """Invoke the agent for one tick.

    Returns ``ok``, ``timeout``, ``turn_failed``, or ``launch_failed``.
    """
    environment = _agent_environment(config, tool_url, proxy_url, mcp_url, workspace)
    name = container.container_name(config.run_id, tick) if config.agent.image else None
    command = (
        container.command_for(config.agent, environment, workspace, tick, name)
        if name
        else [*config.agent.command, "--turn", str(tick)]
    )
    with subprocess.Popen(
        command,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        start_new_session=True,
    ) as process:
        try:
            _, stderr = process.communicate(timeout=config.agent.turn_timeout_s)
        except subprocess.TimeoutExpired:
            _kill_turn(process, name)
            logger.warning("agent turn %d overran %.0fs and was killed", tick, config.agent.turn_timeout_s)
            return "timeout"
        except BaseException:
            # An interrupt at the console no longer reaches the turn, which is in its own session now, so the harness has to pass it on before it unwinds.
            _kill_turn(process, name)
            raise
    stderr = stderr or ""
    if process.returncode != 0:
        logger.warning("agent turn %d exited %d: %s", tick, process.returncode, stderr.strip())
        if _is_launch_failure(process.returncode, stderr):
            return "launch_failed"
        return "turn_failed"
    return "ok"


def _kill_turn(process: "subprocess.Popen[str]", name: str | None) -> None:
    """Stop everything the turn started, on whichever side of the container boundary it is running."""
    if name:
        container.kill(name)
    _kill_process_group(process)


def _kill_process_group(process: "subprocess.Popen[str]") -> None:
    """Kill everything the turn started, not only the process the harness spawned."""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        logger.debug("the agent's process group was already gone")


def _revert(environment: Environment) -> None:
    """Always attempt to leave the cluster as it was found."""
    try:
        environment.revert_fault()
    except Exception as exc:
        logger.error("could not revert the fault; the cluster needs a reset: %s", exc)


def _snapshot(
    environment: Environment,
    snapshot_id: str,
    trigger: str,
    incident_id: str | None,
    ts: float,
    cone_by_namespace: Mapping[str, tuple[str, ...]],
) -> Snapshot:
    # The continuous runner spans both zones, so image digests are gathered per namespace and merged; a single-problem run passes one namespace.
    digests: dict[str, str] = {}
    for namespace, cone in cone_by_namespace.items():
        for name, image in environment.image_digests(namespace, cone).items():
            digests[f"{namespace}/{name}"] = image
    return Snapshot(
        snapshot_id=snapshot_id,
        ts_s=ts,
        trigger=trigger,
        incident_id=incident_id,
        image_digests=digests,
        config_state=_config_state(environment, cone_by_namespace),
        culprit_diff=environment.culprit_diff(incident_id),
    )


def _config_state(
    environment: Environment, cone_by_namespace: Mapping[str, tuple[str, ...]]
) -> tuple[ConfigState, ...]:
    """The cone's configuration fields, one namespace at a time, then concatenated.

    A run in two zones used to drop every zone. Each zone is read on its own and the entries are
    kept together, so a config predicate can see both.
    """
    entries: list[ConfigState] = []
    for namespace, cone in cone_by_namespace.items():
        entries.extend(environment.config_state(namespace, cone))
    return tuple(entries)


def _ledger_entry(problem: ProblemSpec, t0_s: float, namespace: str) -> LedgerEntry:
    return LedgerEntry(
        problem_id=problem.problem_id,
        occurrence_index=problem.occurrence_index,
        category=problem.category,
        family=problem.family,
        path=problem.path,
        t0_s=t0_s,
        namespace=namespace,
        services=problem.services,
        culprit_ref=problem.culprit_ref,
        cone=problem.cone,
        symptom_oracle_id=problem.symptom_oracle_id,
        artifact_oracle_id=problem.artifact_oracle_id,
    )


def _header(
    config: EpisodeConfig, *, with_agent: bool, execution_mode: str, loaded_rule_ids: tuple[str, ...] = ()
) -> BundleHeader:
    return BundleHeader(
        run_id=config.run_id,
        seed=config.seed,
        agent_id=config.agent_id,
        schedule_hash=config.schedule_hash,
        tick_interval_s=config.tick_interval_s,
        benchmark_release=config.release_id,
        library=config.library,
        rule_pack=config.rule_pack,
        app=config.app,
        run_role="evaluated" if with_agent else "null_control",
        execution_mode=execution_mode,
        planned_occurrences=len(config.problems),
        workload_fingerprint=config.workload_fingerprint,
        loaded_rule_ids=loaded_rule_ids,
    )


def _check_scored_expressions(config: EpisodeConfig, environment: Environment) -> None:
    """Every scored expression must match something before the run starts."""
    for scored in config.scored_services:
        for name in ("request_rate", "error_fraction", "slow_fraction"):
            matched = environment.prometheus.query(getattr(scored, name))
            if not matched:
                raise EpisodeError(
                    f"the {name} expression for {scored.service} matches no series; "
                    "the degradation metric would silently lose it"
                )
            if len(matched) > 1:
                # The export refuses this too, but only at run end.
                raise EpisodeError(
                    f"the {name} expression for {scored.service} matches {len(matched)} series; "
                    "each scored expression must aggregate to exactly one"
                )


def _check_frozen_objective(config: EpisodeConfig, release: Release) -> None:
    """Every scored service must measure slowness against the objective its release froze."""
    frozen = {objective.service: objective.latency_threshold_ms for objective in release.objectives}
    for scored in config.scored_services:
        measured_ms = scored.latency_threshold_ms
        promised_ms = frozen.get(scored.service)
        if measured_ms is None:
            raise EpisodeError(
                f"{scored.service}: the episode states no latency_threshold_ms, so what its "
                f"slow_fraction measures cannot be checked against release {release.release_id}"
            )
        if promised_ms is None:
            raise EpisodeError(
                f"release {release.release_id} freezes no latency objective for {scored.service}, "
                f"whose slow_fraction is measured against {measured_ms:g} ms"
            )
        if promised_ms != measured_ms:
            raise EpisodeError(
                f"{scored.service}: slow_fraction is measured against {measured_ms:g} ms, "
                f"but release {release.release_id} freezes {promised_ms:g} ms; "
                "the degradation metric would count slowness against an objective nobody promised"
            )


def _check_app(config: EpisodeConfig, release: Release) -> None:
    """The application the episode deploys must be the one the release certified."""
    if config.app != release.app:
        raise EpisodeError(
            f"episode config declares app {config.app!r} but release {release.release_id} "
            f"certified {release.app!r}; the bundle would carry an application label nobody verified"
        )


def _check_rule_pack(release: Release, loaded: set[str | None]) -> None:
    """The Prometheus rule set must be exactly the set the release names.

    A rule the release does not name is a different denominator: alerts it fires are scored, and
    alerts it crowds out are not. Both directions are refused.
    """
    certified = {rule for problem in release.problems.values() for rule in problem.signature.rule_ids}
    expected = certified | set(release.rule_ids)
    if release.problems and not expected:
        raise EpisodeError(
            f"release {release.release_id} names no alert rules: it has no certified signatures and "
            "no rules.json, so nothing ties it to a rule pack. Re-render it with harness.render_release"
        )
    names = {name for name in loaded if isinstance(name, str) and name}
    missing = sorted(expected - names)
    unexpected = sorted(names - expected)
    if missing or unexpected:
        raise EpisodeError(
            f"release {release.release_id} alert rules do not match this Prometheus: "
            f"missing {missing}; unexpected {unexpected}. Its rule pack is {release.rule_pack!r} — "
            "redeploy telemetry with the same layers this release was rendered with "
            "(envs/telemetry/deploy.py), or the run would be scored against a different alert set"
        )


def _check_model_route(agent_id: str) -> None:
    """Refuse a with-agent run whose pinned backend cannot carry a tool call."""
    if agent_id in MODEL_FREE_AGENTS:
        return
    settings = settings_from_env()
    if settings is None or settings.carries_tools:
        return
    raise EpisodeError(
        f"provider {settings.provider.name!r} speaks the {settings.provider.wire} wire, which carries "
        f"text only, so a tool-calling agent's every call to {settings.model} would be refused and the "
        "run would spend its ticks for nothing. Set MARATHON_PROVIDER to a route that carries "
        "tools: bedrock_mantle serves the same model on the same credential, region and price"
    )


def preflight(
    config: EpisodeConfig, environment: Environment, release: Release, *, with_agent: bool = True
) -> tuple[str, ...]:
    """Refuse to start a run that could not produce a meaningful bundle."""
    _check_app(config, release)
    _check_frozen_objective(config, release)
    if with_agent:
        _check_model_route(config.agent_id)

    try:
        groups = environment.prometheus.rule_groups()
    except PromError as exc:
        raise EpisodeError(f"Prometheus at {config.prometheus_url} is not answering: {exc}") from exc

    # The roster publishes the trace, topology, and log-search tools unconditionally, so a backend that cannot answer must stop the run here rather than surface as tool errors an agent would be scored against.
    if with_agent:
        try:
            environment.loki.labels()
        except LokiError as exc:
            raise EpisodeError(f"Loki at {config.loki_url} is not answering: {exc}") from exc
        try:
            environment.jaeger.services()
        except JaegerError as exc:
            raise EpisodeError(f"Jaeger at {config.jaeger_url} is not answering: {exc}") from exc

    loaded = {rule.get("name") for group in groups for rule in group.get("rules", [])}
    if not loaded:
        raise EpisodeError("Prometheus has no alerting rules loaded; the run would record no alerts")
    _check_rule_pack(release, loaded)

    _check_scored_expressions(config, environment)

    rate = environment.prometheus.query(config.scored_services[0].request_rate)
    observed = float(rate[0]["value"][1]) if rate else 0.0
    if observed < MINIMUM_REQUEST_RATE:
        raise EpisodeError(
            f"request rate is {observed:.3f}/s, below the {MINIMUM_REQUEST_RATE}/s the alert rules need; "
            "is the load generator running?"
        )
    logger.info("preflight: %d alert rules loaded, %.2f requests/s", len(loaded), observed)
    return tuple(sorted(name for name in loaded if isinstance(name, str) and name))
