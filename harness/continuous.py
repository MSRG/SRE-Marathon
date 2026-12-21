"""Inject and revert scheduled faults while recording a continuous episode."""

import logging
import math
import os
import time
from pathlib import Path

from harness.alerts import AlertDrain
from harness.clock import EpisodeClock
from harness.config import EpisodeConfig, ScheduledProblem
from harness.episode import (
    Environment,
    _header,
    _ledger_entry,
    _record_probes,
    _refresh_series,
    _require_agent_launch,
    _run_tick,
    _serve,
    _snapshot,
    preflight,
)
from harness.errors import HarnessError
from harness.proxy import preflight_upstream, settings_from_env
from harness.recorder import Recorder
from scoring.records import Event
from scoring.release import Release

logger = logging.getLogger("marathon.harness.continuous")


def run_continuous_episode(
    config: EpisodeConfig,
    environment: Environment,
    out_dir: Path,
    *,
    release: Release,
    with_agent: bool = True,
    execution_mode: str = "live",
) -> Path:
    """Run one continuous episode over ``config.problems`` and return the sealed bundle's path."""
    loaded_rules = preflight(config, environment, release, with_agent=with_agent)
    settings = settings_from_env() if with_agent else None
    if settings:
        preflight_upstream(settings)

    schedule = _schedule(config)
    cone_by_namespace = _cones_by_namespace(config)

    clock = EpisodeClock.starting_now()
    recorder = Recorder(
        out_dir / config.run_id,
        _header(config, with_agent=with_agent, execution_mode=execution_mode, loaded_rule_ids=loaded_rules),
        clock,
    )
    if with_agent:
        _require_agent_launch(config, recorder)
    agent_workspace = out_dir / f"{config.run_id}.workspace"
    agent_workspace.mkdir(parents=True, exist_ok=True)
    drain = AlertDrain(environment.prometheus, recorder)
    snapshot_count = 0

    def on_resolution(incident_id: str | None) -> None:
        nonlocal snapshot_count
        snapshot_count += 1
        snapshot_id = f"s{snapshot_count}"
        recorder.add_snapshot(
            lambda ts: _snapshot(environment, snapshot_id, "resolution_claim", incident_id, ts, cone_by_namespace)
        )

    servers = _serve(config, recorder, environment, drain, clock, on_resolution, settings)

    applied: list[tuple[str, int]] = []
    active: set[tuple[str, int]] = set()
    # The occurrences the ledger records, which is not the same set as the schedule's: a failed injection stays in `active` so teardown still reverts a half-applied one, and never lands here, so nothing downstream of the ledger can describe it.
    landed: set[tuple[str, int]] = set()

    def probe_fn(scheduled: ScheduledProblem) -> tuple[str, str]:
        return environment.probe_at(scheduled.frontend_url, scheduled.spec.probe)

    try:
        for tick in range(1, config.ticks + 1):
            servers.proxy.set_tick(tick)
            for key, scheduled, onset_tick, revert_tick in schedule:
                if onset_tick == tick and key not in active:
                    # The flag goes up before the call, as in the single-problem runner: a half-applied injection must still be reverted at teardown.
                    active.add(key)
                    applied.append(key)
                    try:
                        environment.injections[key].apply()
                    except RuntimeError as exc:
                        # One failed injection must not cost the run: the other faults still happen and the bundle still seals.
                        logger.error(
                            "could not inject %s: %s; the run continues without it", scheduled.spec.fault_key, exc
                        )
                        recorder.append(
                            lambda ts, k=key: Event(ts_s=ts, kind="injection_failed", target=f"{k[0]}/{k[1]}")
                        )
                        continue
                    landed.add(key)
                    t0_s = clock.now_s()
                    recorder.append(
                        lambda _ts, problem=scheduled, t0=t0_s: _ledger_entry(problem.spec, t0, problem.namespace)
                    )
                    logger.info("injected %s at t=%.1fs (tick %d)", scheduled.spec.fault_key, t0_s, tick)
                elif revert_tick == tick and key in active:
                    # Probe while the fault is still injected, then lift it. _run_tick records the
                    # open ticks; this probe is the one taken at revert.
                    if key in landed and _probe_before_lift(tick, revert_tick, config.ticks):
                        _record_probes(recorder, tick, (scheduled,), probe_fn)
                    _revert(environment, recorder, key)
                    active.discard(key)

            # Read from what landed rather than from the schedule: probing an occurrence whose injection failed would put probe records in the bundle for an occurrence the same bundle's ledger denies.
            open_problems = [
                scheduled for key, scheduled, onset, revert in schedule if onset <= tick < revert and key in landed
            ]
            _run_tick(
                config,
                environment,
                recorder,
                drain,
                servers.plane,
                clock,
                tick,
                servers.tool_url,
                servers.proxy_url,
                servers.mcp_url,
                agent_workspace,
                with_agent,
                open_problems,
                probe_fn,
            )
            _refresh_series(config, environment, recorder, clock)
    finally:
        try:
            _close_out(config, environment, recorder, clock, cone_by_namespace, active, applied)
        finally:
            servers.shutdown()

    return recorder.seal()


def _close_out(
    config: EpisodeConfig,
    environment: Environment,
    recorder: Recorder,
    clock: EpisodeClock,
    cone_by_namespace: dict[str, tuple[str, ...]],
    active: set[tuple[str, int]],
    applied: list[tuple[str, int]],
) -> None:
    """Record what the agent left, revert every fault still injected, and close the bundle."""
    try:
        recorder.add_snapshot(lambda ts: _snapshot(environment, "run-end", "run_end", None, ts, cone_by_namespace))
    except (OSError, ValueError) as exc:
        logger.error("could not capture the run-end snapshot: %s", exc)
        recorder.append(lambda ts: Event(ts_s=ts, kind="run_end_snapshot_failed", target="run-end"))
    finally:
        for key in reversed(applied):
            if key in active:
                _revert(environment, recorder, key)
                active.discard(key)
    # Guarded for the same reason the snapshot above is, and the reverts below it: by this point the run has already happened and the bundle already holds it.
    try:
        _refresh_series(config, environment, recorder, clock)
    except HarnessError as exc:
        logger.error("could not refresh the series at run end; the bundle keeps what it has: %s", exc)
    recorder.close_tick(config.ticks)


REVERT_ATTEMPTS = int(os.environ.get("MARATHON_REVERT_ATTEMPTS", "3"))
"""How many times a failed revert is retried before the cluster is called dirty."""

REVERT_BACKOFF_S = float(os.environ.get("MARATHON_REVERT_BACKOFF_S", "5.0"))


def _revert(environment: Environment, recorder: Recorder, key: tuple[str, int]) -> None:
    """Always attempt to revert one fault; a failure is logged, not raised, so teardown continues."""
    last: Exception | None = None
    for attempt in range(1, REVERT_ATTEMPTS + 1):
        try:
            environment.injections[key].revert()
            recorder.append(lambda ts: Event(ts_s=ts, kind="revert", target=f"{key[0]}/{key[1]}"))
            if attempt > 1:
                logger.info("reverted %s on attempt %d", key, attempt)
            return
        except Exception as exc:
            last = exc
            if attempt < REVERT_ATTEMPTS:
                logger.warning("could not revert %s (attempt %d of %d): %s", key, attempt, REVERT_ATTEMPTS, exc)
                time.sleep(REVERT_BACKOFF_S)
    logger.error("could not revert %s after %d attempts; the cluster needs a reset: %s", key, REVERT_ATTEMPTS, last)


def _probe_before_lift(tick: int, revert_tick: int, last_tick: int) -> bool:
    """Whether ``tick`` is the probe recorded immediately before this occurrence is lifted.

    The open ticks, ``onset <= tick < revert``, are probed by the tick runner. This one is extra,
    and only when the lift falls inside the episode.
    """
    return tick == revert_tick <= last_tick


def _schedule(config: EpisodeConfig) -> list[tuple[tuple[str, int], ScheduledProblem, int, int]]:
    """Turn each scheduled problem into (key, problem, onset_tick, revert_tick)."""
    rows: list[tuple[tuple[str, int], ScheduledProblem, int, int]] = []
    for scheduled in config.problems:
        key = (scheduled.spec.problem_id, scheduled.spec.occurrence_index)
        onset_tick = math.floor(scheduled.onset_s / config.tick_interval_s) + 1
        if scheduled.duration_s is None:
            revert_tick = config.ticks + 1
        else:
            revert_tick = onset_tick + max(1, math.ceil(scheduled.duration_s / config.tick_interval_s))
        rows.append((key, scheduled, onset_tick, revert_tick))
    return rows


def _cones_by_namespace(config: EpisodeConfig) -> dict[str, tuple[str, ...]]:
    """The union of every problem's causal cone, grouped by the zone it runs in, for snapshots."""
    grouped: dict[str, set[str]] = {}
    for scheduled in config.problems:
        grouped.setdefault(scheduled.namespace, set()).update(scheduled.spec.cone)
    return {namespace: tuple(sorted(cone)) for namespace, cone in grouped.items()}
