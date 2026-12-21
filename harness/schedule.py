"""Generate seeded fault storms from a library and an episode template."""

from __future__ import annotations

import argparse
import copy
import math
import random
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from faults.taxonomy_weights import CATEGORY_WEIGHTS, renormalize, shares

DEFAULT_INTENSITY_RATIO = 4.0
"""How much faster problems arrive at the end of the ramp than at its start."""

MAX_DELAY_TICKS = 5
"""How far an arrival may slide later when every eligible deployment is locked at its own onset."""

HOLD_S = 720.0
"""Twelve minutes for every problem.

At a 120 second tick that is six turns while the fault is up, plus the probe taken at revert
before the lift.
"""


def duration_s(row: Mapping[str, object]) -> float:
    """How long this row is held."""
    del row
    return HOLD_S


NAMESPACE = "*"
"""The whole application, as a thing a problem can hold."""

NAMESPACE_WIDE = frozenset({"cluster", "complex"})
"""Injectors whose faults reach past the deployments their card names."""

SHARED_RESOURCE: Mapping[str, str] = {
    "otel.": "flagd",
    "service.service_dns_resolution_failure": "coredns",
    "service.cluster_dns_nxdomain": "coredns",
}
"""One more resource a fault holds, beyond the deployments its card names, by fault-key prefix."""


def targets_of(row: Mapping[str, object]) -> tuple[str, ...]:
    return tuple(str(target) for target in row.get("targets") or ())


def occupies(row: Mapping[str, object]) -> tuple[str, ...]:
    """Everything a row holds for its window, which no other problem may hold at the same time."""
    fault_key = str(row.get("fault_key", ""))
    if fault_key.partition(".")[0] in NAMESPACE_WIDE:
        return (NAMESPACE,)
    shared = next((held for prefix, held in SHARED_RESOURCE.items() if fault_key.startswith(prefix)), None)
    targets = targets_of(row)
    return (*targets, shared) if shared else targets


@dataclass(frozen=True)
class Placement:
    """One problem placed on the episode clock: which library row, from which tick, for how many."""

    row: Mapping[str, object]
    occurrence_index: int
    onset_tick: int
    ticks_held: int

    @property
    def targets(self) -> tuple[str, ...]:
        return targets_of(self.row)

    @property
    def held(self) -> tuple[str, ...]:
        return occupies(self.row)

    @property
    def end_tick(self) -> int:
        """The tick the fault is reverted in; it is live over ``[onset_tick, end_tick)``."""
        return self.onset_tick + self.ticks_held


@dataclass(frozen=True)
class Storm:
    """A generated schedule and what it could not fit."""

    placements: tuple[Placement, ...]
    requested: int
    ticks: int
    targets: Mapping[str, int] = field(default_factory=dict)
    """The category counts the storm aimed for, when it was drawn against a mix; empty otherwise."""

    @property
    def categories(self) -> dict[str, int]:
        counted: dict[str, int] = {}
        for placement in self.placements:
            category = str(placement.row.get("category"))
            counted[category] = counted.get(category, 0) + 1
        return counted

    @property
    def achieved(self) -> int:
        return len(self.placements)

    @property
    def injectors(self) -> dict[str, int]:
        """How many problems each injector contributed, so a class the storm could not fit is visible."""
        counted: dict[str, int] = {}
        for placement in self.placements:
            injector = str(placement.row.get("fault_key", "")).partition(".")[0]
            counted[injector] = counted.get(injector, 0) + 1
        return counted


def arrivals(count: int, ramp_s: float, ratio: float, rng: random.Random) -> list[float]:
    """Onsets of an inhomogeneous Poisson process whose rate rises linearly across the ramp."""
    if ramp_s <= 0 or ratio < 1.0:
        raise ValueError("the ramp must be positive and the intensity ratio at least one")
    kept: list[float] = []
    while len(kept) < count:
        candidate = rng.uniform(0.0, ramp_s)
        if rng.random() * ratio <= 1.0 + (ratio - 1.0) * candidate / ramp_s:
            kept.append(candidate)
    return sorted(kept)


def _free(held: Sequence[tuple[int, int]], start: int, end: int) -> bool:
    """Whether a deployment is free over ``[start, end)`` with a clear tick either side."""
    return all(end < other_start or other_end < start for other_start, other_end in held)


def _fits(held: Mapping[str, list[tuple[int, int]]], keys: Sequence[str], start: int, end: int) -> bool:
    """Whether every resource a row holds is free over ``[start, end)``."""
    watched = held.keys() if NAMESPACE in keys else (*keys, NAMESPACE)
    return all(_free(held.get(key, ()), start, end) for key in watched)


@dataclass
class _Mix:
    """What a storm drawn against category targets has placed so far."""

    targets: Mapping[str, int]
    weights: Mapping[str, float]
    placed: dict[str, int] = field(default_factory=dict)

    def choose(self, fitting: Mapping[str, int], arrival: int, count: int) -> str:
        """The category this arrival goes to, among those with a row that fits (``fitting`` maps each to its first row's position in the draw order, which breaks ties)."""
        short = [c for c in fitting if self.placed.get(c, 0) < self.targets.get(c, 0)]
        if short:
            return max(
                short, key=lambda c: (self.targets[c] * (arrival + 1) / count - self.placed.get(c, 0), -fitting[c])
            )
        extra = {c: max(0, self.placed.get(c, 0) - self.targets.get(c, 0)) for c in self.weights}
        overflow = sum(extra.values())
        return max(fitting, key=lambda c: (self.weights.get(c, 0.0) * (overflow + 1) - extra.get(c, 0), -fitting[c]))


def _place(
    rows: Sequence[Mapping[str, object]],
    admissible: Callable[[Mapping[str, object]], bool],
    mix: _Mix | None,
    arrival: int,
    count: int,
    onset_tick: int,
    ramp_ticks: int,
    ticks: int,
    tick_interval_s: float,
    held: Mapping[str, list[tuple[int, int]]],
    used: Mapping[str, int],
    rng: random.Random,
    duration_offset_s: float,
) -> Placement | None:
    """The best problem for one arrival: soonest, longest, and least often used already."""
    order = sorted(rows, key=lambda row: (used.get(str(row["problem_id"]), 0), rng.random()))
    pool = [row for row in order if admissible(row)]
    full = {
        str(row["problem_id"]): max(1, math.ceil((duration_s(row) + duration_offset_s) / tick_interval_s))
        for row in pool
    }
    longest = max(full.values(), default=1)
    for delay in range(MAX_DELAY_TICKS + 1):
        start = onset_tick + delay
        # An arrival may slide a few ticks when its deployment is busy, but never into the settle window: the regime's whole claim about that window is that nothing new is injected in it.
        if start > ramp_ticks:
            return None
        # A requested extension must not be silently undone by shortening a hold.
        for shrink in range(longest if duration_offset_s == 0 else 1):
            first: dict[str, tuple[int, Mapping[str, object], int]] = {}
            for position, row in enumerate(pool):
                category = str(row.get("category"))
                if category in first and mix is not None:
                    continue
                length = full[str(row["problem_id"])] - shrink
                # The fault is reverted at `start + length`, and a run only reaches `ticks`; a later revert tick leaves the harness's teardown to undo it instead.
                if length < 1 or start + length > ticks or not _fits(held, occupies(row), start, start + length):
                    continue
                if mix is None:
                    return Placement(row, used.get(str(row["problem_id"]), 0), start, length)
                first[category] = (position, row, length)
            if first:
                category = mix.choose({c: entry[0] for c, entry in first.items()}, arrival, count)
                _, row, length = first[category]
                mix.placed[category] = mix.placed.get(category, 0) + 1
                return Placement(row, used.get(str(row["problem_id"]), 0), start, length)
    return None


def taxonomy_targets(rows: Sequence[Mapping[str, object]], count: int) -> tuple[dict[str, int], dict[str, float]]:
    """The taxonomy's category shares (`faults/taxonomy_weights.py`) over the categories ``rows`` can supply."""
    weights = renormalize(CATEGORY_WEIGHTS, {str(row.get("category")) for row in rows})
    return shares(weights, count), weights


def generate(
    rows: Sequence[Mapping[str, object]],
    *,
    count: int,
    ramp_s: float,
    settle_s: float,
    tick_interval_s: float,
    seed: int,
    ratio: float = DEFAULT_INTENSITY_RATIO,
    admissible: Callable[[Mapping[str, object]], bool] | None = None,
    taxonomy_mix: bool = False,
    duration_offset_s: float = 0.0,
) -> Storm:
    """Place ``count`` problems across the ramp, or as many as the deployment locks allow."""
    if not math.isfinite(duration_offset_s) or duration_offset_s < 0:
        raise ValueError("duration_offset_s must be finite and nonnegative")
    if not rows:
        raise ValueError("the library has no schedulable rows to storm with")
    ticks = math.ceil((ramp_s + settle_s) / tick_interval_s)
    ramp_ticks = math.ceil(ramp_s / tick_interval_s)
    rng = random.Random(seed)
    held: dict[str, list[tuple[int, int]]] = {}
    used: dict[str, int] = {}
    placements: list[Placement] = []
    # Without a filter or a mix the rows are the pool as given, every one admissible.
    admit = admissible or (lambda row: not taxonomy_mix or bool(row.get("schedulable", True)))
    mix = None
    if taxonomy_mix:
        pool = [row for row in rows if admit(row)]
        if not pool:
            raise ValueError("the library has no admissible rows to storm with")
        mix = _Mix(*taxonomy_targets(pool, count))

    for arrival, onset_s in enumerate(arrivals(count, ramp_s, ratio, rng)):
        onset_tick = math.floor(onset_s / tick_interval_s) + 1
        placement = _place(
            rows,
            admit,
            mix,
            arrival,
            count,
            onset_tick,
            ramp_ticks,
            ticks,
            tick_interval_s,
            held,
            used,
            rng,
            duration_offset_s,
        )
        if placement is None:
            continue
        for key in placement.held:
            held.setdefault(key, []).append((placement.onset_tick, placement.end_tick))
        used[str(placement.row["problem_id"])] = placement.occurrence_index + 1
        placements.append(placement)

    return Storm(tuple(placements), requested=count, ticks=ticks, targets=dict(mix.targets) if mix else {})


def candidate_filter(pattern: str = "", exclude: str = "") -> Callable[[Mapping[str, object]], bool]:
    """Admitted rows, plus the unadmitted rows whose id matches ``pattern`` in full, less any row whose id matches ``exclude`` in full."""
    matcher = re.compile(pattern) if pattern else None
    excluded = re.compile(exclude) if exclude else None

    def admissible(row: Mapping[str, object]) -> bool:
        problem_id = str(row["problem_id"])
        if excluded is not None and excluded.fullmatch(problem_id):
            return False
        if row.get("schedulable", True):
            return True
        return matcher is not None and "unschedulable_reason" not in row and bool(matcher.fullmatch(problem_id))

    return admissible


PROBLEM_KEYS = (
    "problem_id",
    "category",
    "family",
    "path",
    "services",
    "culprit_ref",
    "cone",
    "symptom_oracle_id",
    "artifact_oracle_id",
    "fault_key",
    "targets",
    "probe",
)
"""The library fields an episode's problem entry carries, in the order the hand-written configs use."""


def _problem(placement: Placement, tick_interval_s: float) -> dict[str, object]:
    entry: dict[str, object] = {
        "onset_s": (placement.onset_tick - 1) * tick_interval_s,
        "duration_s": placement.ticks_held * tick_interval_s,
        "occurrence_index": placement.occurrence_index,
    }
    # Each field is copied on its own. One deepcopy of the whole entry would keep a list that the
    # library stored under two keys as one object, and the YAML writer would then emit an alias.
    entry.update({key: copy.deepcopy(placement.row[key]) for key in PROBLEM_KEYS if key in placement.row})
    return entry


def render(
    storm: Storm,
    template: Mapping[str, object],
    *,
    run_id: str,
    seed: int,
    release_id: str,
    library_version: str = "",
    rule_pack: str = "",
    scored_services: object = None,
    dollar_budget: float | None = None,
) -> dict:
    """The episode config for this storm: the template's environment, this storm's problems."""
    episode = {key: value for key, value in template.items() if key not in ("problems", "problem")}
    episode["run_id"] = run_id
    episode["seed"] = seed
    episode["release_id"] = release_id
    if library_version:
        episode["versions"] = {**episode["versions"], "library": library_version}
    if rule_pack:
        episode["versions"] = {**episode["versions"], "rule_pack": rule_pack}
    if dollar_budget is not None:
        episode["agent"] = {**episode["agent"], "dollar_budget": dollar_budget}
    episode["ticks"] = storm.ticks
    if scored_services is not None:
        episode["scored_services"] = scored_services
    episode["problems"] = [_problem(placement, float(template["tick_interval_s"])) for placement in storm.placements]
    return episode


def _header(storm: Storm, arguments: argparse.Namespace) -> str:
    ramp_min, settle_min = arguments.ramp_s / 60.0, arguments.settle_s / 60.0
    return (
        f"# Escalation storm, seed {arguments.seed}: {storm.achieved} problems arriving over "
        f"{ramp_min:g} minutes at a\n"
        f"# rate rising {arguments.ratio:g}-fold, then {settle_min:g} minutes in which nothing new is "
        "injected and every\n"
        "# fault still held is reverted on its own schedule.\n"
        "#\n"
        "# Generated by `python -m harness.schedule`; regenerate rather than edit. The same seed and\n"
        "# the same library give byte-identical output. Problems recur — one library row can carry\n"
        "# several occurrences — and no two problems on one deployment overlap, because the actuator\n"
        "# holds a lock per Deployment and would refuse the second at runtime.\n"
        + (
            f"# Duration offset: +{arguments.duration_offset_s:g}s before tick rounding; holds are not shortened.\n"
            if arguments.duration_offset_s
            else ""
        )
        + _mix_header(storm, arguments)
    )


def _mix_header(storm: Storm, arguments: argparse.Namespace) -> str:
    """Target against achieved per category, and the candidate pattern, for a storm drawn with a mix."""
    if not storm.targets and not arguments.candidates and not arguments.exclude:
        return ""
    lines = ["#", "# Category mix: target -> achieved, taxonomy shares, best effort under the locks."]
    achieved = storm.categories
    for category in sorted({*storm.targets, *achieved}, key=lambda c: (-storm.targets.get(c, 0), c)):
        lines.append(f"#   {category}: {storm.targets.get(category, 0)} -> {achieved.get(category, 0)}")
    if arguments.candidates:
        lines.append(f"# Candidates drawn alongside admitted rows: problem_id matching {arguments.candidates!r}.")
    if arguments.exclude:
        lines.append(f"# Excluded from this storm: problem_id matching {arguments.exclude!r}.")
    return "\n".join(lines) + "\n"


def _library_rows(library: Path) -> list[Mapping[str, object]]:
    document = yaml.safe_load(library.read_text(encoding="utf-8"))
    return document["problems"] if isinstance(document, dict) else document


def _schedulable(library: Path) -> list[Mapping[str, object]]:
    return [row for row in _library_rows(library) if row.get("schedulable", True)]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--template", type=Path, required=True, help="the episode config to take the environment from")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--n", type=int, default=60, help="how many problems the storm asks for")
    parser.add_argument("--ramp-s", type=float, default=3600.0)
    parser.add_argument("--settle-s", type=float, default=1800.0)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--ratio", type=float, default=DEFAULT_INTENSITY_RATIO)
    parser.add_argument(
        "--duration-offset-s",
        type=float,
        default=0.0,
        help="nonnegative seconds added to each hold before tick rounding; positive offsets disable hold shortening",
    )
    parser.add_argument("--run-id", default="", help="defaults to the output file's name")
    parser.add_argument("--release-id", default="", help="defaults to the template's")
    parser.add_argument("--library-version", default="", help="the pool label; defaults to the template's")
    parser.add_argument("--rule-pack", default="", help="the alert pack label; defaults to the template's")
    parser.add_argument("--scored-services", type=Path, help="a YAML file whose scored_services replace the template's")
    parser.add_argument(
        "--dollar-budget",
        type=float,
        default=None,
        help="the agent's spending cap; defaults to the template's, which was sized for its own episode",
    )
    parser.add_argument(
        "--taxonomy-mix",
        action="store_true",
        help="aim the category counts at the taxonomy's shares, best effort under the locks",
    )
    parser.add_argument(
        "--candidates",
        default="",
        help="also draw unswept rows whose problem_id fully matches this regex",
    )
    parser.add_argument(
        "--exclude",
        default="",
        help="never draw rows whose problem_id fully matches this regex, admitted or not",
    )
    arguments = parser.parse_args(argv)
    if not math.isfinite(arguments.duration_offset_s) or arguments.duration_offset_s < 0:
        parser.error("--duration-offset-s must be finite and nonnegative")
    for flag in ("candidates", "exclude"):
        try:
            re.compile(getattr(arguments, flag))
        except re.error as error:
            parser.error(f"--{flag} is not a regular expression: {error}")
    if arguments.dollar_budget is not None and arguments.dollar_budget <= 0:
        # Written straight through, a non-positive cap produces a config `load_episode_config` refuses — after this program has printed success and exited zero.
        parser.error(f"--dollar-budget must be positive, not {arguments.dollar_budget}")

    template = yaml.safe_load(arguments.template.read_text(encoding="utf-8"))
    filtered = bool(arguments.candidates or arguments.exclude)
    mixed = arguments.taxonomy_mix or filtered
    rows = _library_rows(arguments.library) if mixed else _schedulable(arguments.library)
    storm = generate(
        rows,
        count=arguments.n,
        ramp_s=arguments.ramp_s,
        settle_s=arguments.settle_s,
        tick_interval_s=float(template["tick_interval_s"]),
        seed=arguments.seed,
        ratio=arguments.ratio,
        admissible=candidate_filter(arguments.candidates, arguments.exclude) if filtered else None,
        taxonomy_mix=arguments.taxonomy_mix,
        duration_offset_s=arguments.duration_offset_s,
    )
    scored = (
        yaml.safe_load(arguments.scored_services.read_text(encoding="utf-8"))["scored_services"]
        if arguments.scored_services
        else None
    )
    episode = render(
        storm,
        template,
        run_id=arguments.run_id or arguments.out.stem,
        seed=arguments.seed,
        release_id=arguments.release_id or str(template["release_id"]),
        library_version=arguments.library_version,
        rule_pack=arguments.rule_pack,
        scored_services=scored,
        dollar_budget=arguments.dollar_budget,
    )
    arguments.out.parent.mkdir(parents=True, exist_ok=True)
    arguments.out.write_text(
        _header(storm, arguments)
        + "\n"
        + yaml.safe_dump(episode, sort_keys=False, default_flow_style=False, width=200),
        encoding="utf-8",
    )

    distinct = len({str(placement.row["problem_id"]) for placement in storm.placements})
    mix = ", ".join(f"{count} {injector}.*" for injector, count in sorted(storm.injectors.items()))
    print(
        f"{arguments.out}: {storm.achieved} of {storm.requested} problems over {storm.ticks} ticks, "
        f"{distinct} distinct library rows, "
        f"{len({target for placement in storm.placements for target in placement.targets})} deployments; "
        f"{mix}"
    )
    absent = {str(row["fault_key"]).partition(".")[0] for row in rows} - set(storm.injectors)
    if absent:
        print(f"  no room for any {', '.join(sorted(f'{name}.*' for name in absent))} problem at this density")
    if storm.achieved < storm.requested:
        print(
            f"  {storm.requested - storm.achieved} arrivals could not be placed: every eligible "
            "deployment was locked at their onset and neither shortening nor delaying freed one"
        )
    if storm.targets:
        achieved = storm.categories
        print(
            "  category target -> achieved: "
            + ", ".join(
                f"{c} {storm.targets.get(c, 0)}->{achieved.get(c, 0)}" for c in sorted({*storm.targets, *achieved})
            )
        )
    awaiting = sorted({str(p.row["problem_id"]) for p in storm.placements if not p.row.get("schedulable", True)})
    if awaiting:
        print(f"  awaiting admission ({len(awaiting)}): {' '.join(awaiting)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
