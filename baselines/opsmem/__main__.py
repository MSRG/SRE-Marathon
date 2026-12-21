"""OpsMem — a published dual-memory diagnosis method, inside the lifecycle shell."""

import argparse
import functools
import json
import logging
import shutil
import sys
import urllib.error
import urllib.parse
from collections.abc import Callable, Sequence
from pathlib import Path

from baselines import lifecycle
from baselines.common import tools, workspace
from baselines.common.clock import TurnClock
from baselines.common.tools import Session
from baselines.common.workspace import WorkspaceDataError, WorkspaceRoot
from baselines.opsmem import claims, cmr, consolidate, diagnose, schedule
from baselines.opsmem.diagnose import CaseState, Library, Outcome
from baselines.opsmem.errors import InvalidMemory, ModelUnreachable, PlaceholderSeed
from baselines.opsmem.ltm import LongTermMemory

logger = logging.getLogger("marathon.baselines.opsmem")

SEED = Path(__file__).resolve().parent / "seed"
"""The frozen long-term memory the image ships, which every run starts from."""

MANIFEST = "SEED_MANIFEST.json"
FROZEN = "frozen"
"""The status `scripts/build_opsmem_seed.py` writes once the paid pass has run."""

STUB_MODEL = "stub"
"""What the proxy names as its pinned model when it holds no credential and answers from its stub (`harness/proxy.py`)."""

START_SKEW_S = 30.0
"""How much of the turn is gone before this process can read a clock, and after it exits."""

CURRENT = "CURRENT"
"""Names the live generation under `opsmem/ltm/`."""


def run_turn(session: Session, checkpoint: workspace.Checkpoint, turn: int, clock: TurnClock, embed: cmr.Embed) -> None:
    """One invocation: the shell opens the tick, the method diagnoses, the shell repairs and closes."""
    repaired = {incident.id for incident in checkpoint.incidents.values() if incident.status == "mitigated"}
    tick = lifecycle.open_tick(session, checkpoint, turn)
    try:
        # A decision the last turn had no room for goes first.
        lifecycle.decide_repairs(session, checkpoint, tick.alerts, clock)
        root = WorkspaceRoot.from_environment().directory("opsmem", create=True)
        cases = load_cases(root)
        for case in cases.values():
            if case.incident_id in repaired and not case.repaired:
                case.repaired = True
                save_case(root, case)
        library = load_library(root, embed)
        learning = _to_consolidate(checkpoint, cases)
        _diagnose(session, checkpoint, tick, clock, root, cases, library, slice_s=schedule.CALL_S if learning else 0.0)
        _consolidate(session, checkpoint, clock, root, learning, library)
        lifecycle.decide_repairs(session, checkpoint, tick.alerts, clock)
    finally:
        lifecycle.close_tick(session, checkpoint)


def _diagnose(
    session: Session,
    checkpoint: workspace.Checkpoint,
    tick: lifecycle.Tick,
    clock: TurnClock,
    root: WorkspaceRoot,
    cases: dict[str, CaseState],
    library: Library,
    slice_s: float,
) -> None:
    """Advance the first case in the queue, one model call at a time, while the turn has room."""
    for case in cases.values():
        _publish(session, checkpoint, root, case)
    stalled: set[str] = set()
    while waiting := schedule.queue(checkpoint, cases, tick, frozenset(stalled)):
        case = cases.get(waiting[0]) or _open_case(checkpoint.incidents[waiting[0]], tick)
        if not schedule.allows_call(clock, checkpoint, session, schedule.step_s(case, library) + slice_s):
            return
        cases[case.incident_id] = case
        outcome = diagnose.advance(case, session, library)
        save_case(root, case)
        _publish(session, checkpoint, root, case)
        if outcome is Outcome.UNREACHABLE:
            return
        if outcome is Outcome.STALLED:
            stalled.add(case.incident_id)


def _to_consolidate(checkpoint: workspace.Checkpoint, cases: dict[str, CaseState]) -> list[CaseState]:
    """The reported cases whose incidents are resolved and whose consolidation is unfinished, oldest incident first."""
    return [
        cases[incident.id]
        for incident in checkpoint.incidents.values()
        if incident.status == "resolved"
        and incident.id in cases
        and cases[incident.id].report is not None
        and not consolidate.finished(cases[incident.id])
    ]


def _consolidate(
    session: Session,
    checkpoint: workspace.Checkpoint,
    clock: TurnClock,
    root: WorkspaceRoot,
    learning: list[CaseState],
    library: Library,
) -> None:
    """Give consolidation its slice of the tick: one model call, for the oldest case that is due."""
    for case in learning:
        while not consolidate.finished(case):
            if not schedule.allows_call(clock, checkpoint, session, schedule.CALL_S):
                return
            try:
                memory = consolidate.advance(case, session, library, lambda case: case.repaired)
            except ModelUnreachable as exc:
                logger.warning("%s: the model did not answer during consolidation: %s", case.incident_id, exc)
                return
            # The memory first, then the case that says it was committed.
            if memory is not None:
                save_memory(root, memory)
                library = Library(ltm=memory, embed=library.embed, digest=memory.digest())
            save_case(root, case)
            if consolidate.asked(case):
                return


def _open_case(incident: workspace.Incident, tick: lifecycle.Tick) -> CaseState:
    held = [alert for alert in tick.alerts.get("alerts", []) if str(alert.get("alert_id")) in incident.alert_ids]
    return diagnose.open_case(incident.id, held)


def _publish(session: Session, checkpoint: workspace.Checkpoint, root: WorkspaceRoot, case: CaseState) -> None:
    """Publish the claim a case is holding."""
    incident = checkpoint.incidents.get(case.incident_id)
    if case.pending_claim is None or incident is None:
        return
    diagnosis = claims.decode(case.pending_claim)
    if incident.status != "resolved" and not _holds(incident, diagnosis):
        lifecycle.publish_diagnosis(session, incident, diagnosis)
        workspace.save(checkpoint)
    case.pending_claim = None
    save_case(root, case)


def _holds(incident: workspace.Incident, diagnosis: lifecycle.Diagnosis) -> bool:
    """Whether the guard already accepted this very claim for the incident."""
    claimed = (sorted(diagnosis.services), diagnosis.category, diagnosis.artifact, diagnosis.committed)
    held = incident.rca or {}
    return claimed == (held.get("services"), held.get("category"), held.get("artifact"), held.get("committed"))


def load_cases(root: WorkspaceRoot) -> dict[str, CaseState]:
    """Every case written so far."""
    cases = {}
    for path in sorted(root.directory("stm", create=True).path.glob("*.json")):
        try:
            case = CaseState.from_dict(root.read_json(path))
        except (WorkspaceDataError, KeyError, TypeError, ValueError) as exc:
            logger.warning("the case in %s could not be read, so it starts over: %s", path.name, exc)
            continue
        cases[case.incident_id] = case
    return cases


def save_case(root: WorkspaceRoot, case: CaseState) -> None:
    """Written atomically after every model call."""
    name = urllib.parse.quote(case.incident_id, safe="") + ".json"
    text = json.dumps(case.to_dict(), ensure_ascii=False, indent=2) + "\n"
    root.directory("stm", create=True).atomic_write_text(name, text)


def load_library(root: WorkspaceRoot, embed: cmr.Embed) -> Library:
    """The run's long-term memory, started from the seed on the first tick."""
    store = root.directory("ltm", create=True)
    if not store.file(CURRENT).exists():
        save_memory(root, LongTermMemory.load(SEED))
    current = store.file(CURRENT).read_text(encoding="utf-8").strip()
    older = sorted((path.name for path in store.path.iterdir() if path.is_dir() and path.name < current), reverse=True)
    for generation in (current, *older):
        try:
            ltm = LongTermMemory.load(store.path / generation)
        except InvalidMemory as exc:
            logger.warning(
                "generation %s of the long-term memory does not load, trying an older one: %s", generation, exc
            )
            continue
        return Library(ltm=ltm, embed=embed, digest=ltm.digest())
    logger.warning("no generation of the long-term memory loads, so this tick runs on the image's seed")
    ltm = LongTermMemory.load(SEED)
    return Library(ltm=ltm, embed=embed, digest=ltm.digest())


def save_memory(root: WorkspaceRoot, ltm: LongTermMemory) -> None:
    """Write the memory as a new generation, then point at it."""
    store = root.directory("ltm", create=True)
    generation = f"{len([path for path in store.path.iterdir() if path.is_dir()]):04d}"
    shutil.rmtree(store.path / generation, ignore_errors=True)
    ltm.save(store.directory(generation, create=True).path)
    store.atomic_write_text(CURRENT, generation + "\n")


def refuse_placeholder_seed(pinned_model: Callable[[], str]) -> None:
    """Raise unless the seed is frozen, or no model is being paid for."""
    status = json.loads((SEED / MANIFEST).read_text(encoding="utf-8")).get("status")
    if status == FROZEN:
        return
    model = pinned_model()
    if model != STUB_MODEL:
        raise PlaceholderSeed(
            f"the long-term-memory seed is {status!r}, and the proxy is pinned to {model!r}: run "
            "scripts/build_opsmem_seed.py --record and rebuild the image before a scored run"
        )
    logger.warning("the long-term memory is the placeholder seed; this is acceptable for a dry run only")


def _pinned_model(session: Session) -> str:
    """The model the proxy says it is pinned to, or a word that is not `stub` when it cannot say."""
    if not session.proxy_url:
        return "no proxy"
    try:
        # `Session` has no read of the model list, and adding one is an edit to a module the sibling row's branch shares.
        listed = tools._get(f"{session.proxy_url}/v1/models").get("data") or [{}]
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        return f"unreadable: {exc}"
    return str(listed[0].get("id"))


def _lazy_embedder() -> cmr.Embed:
    """The embedder, loaded on first use."""

    @functools.cache
    def loaded() -> cmr.Embed:
        from baselines.opsmem import embedding

        return embedding.load()

    def embed(texts: Sequence[str]) -> list[list[float]]:
        return loaded()(texts)

    return embed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="One invocation of the OpsMem baseline.")
    parser.add_argument("--turn", type=int, required=True)
    arguments = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="agent: %(message)s")
    clock = TurnClock.from_environment(skew_s=START_SKEW_S)
    session = Session.from_environment()
    refuse_placeholder_seed(lambda: _pinned_model(session))
    run_turn(session, workspace.load(), arguments.turn, clock, _lazy_embedder())
    return 0


if __name__ == "__main__":
    sys.exit(main())
