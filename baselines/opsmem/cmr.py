"""Cross-memory resonance: which long-term entries match what the short-term graph now holds."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from baselines.opsmem.ltm import Case, Link, LongTermMemory, Pattern, Procedure

PAPER_SIGNAL_THRESHOLD = 0.6
"""The paper's and upstream's signal threshold, under BGE-M3."""

SIGNAL_THRESHOLD = 0.691
"""The cosine similarity at which a pattern signal couples with a query signal, under this row's embedder."""

PATTERN_THRESHOLD = 0.6
PROCEDURE_THRESHOLD = 0.6
CASE_THRESHOLD = 0.6
ALIGNMENT_WEIGHT = 0.5
COVERAGE_WEIGHT = 0.5
SIGNAL_TOP_K = 6
PATTERN_TOP_K = 3
PROCEDURE_TOP_K = 3
CASE_TOP_K = 3
"""The rest of the `cmr` block of upstream's released `config.yaml`, which agrees with the paper where both speak."""

Embed = Callable[[Sequence[str]], list[list[float]]]
"""Texts to unit vectors, one row per text, so a dot product is a cosine similarity."""

Normalize = Callable[[list[str]], list[str]]
"""Observables to query signals."""


@dataclass(frozen=True)
class Coupling:
    signal: str
    score: float
    """The best similarity to any query signal, or 0.0 when that fell below the threshold."""
    matched_query_signal: str

    @property
    def active(self) -> bool:
        return self.score > 0.0


@dataclass(frozen=True)
class PatternHit:
    pattern: Pattern
    score: float
    alignment: float
    coverage: float
    couplings: tuple[Coupling, ...]


@dataclass(frozen=True)
class NeighbourHit:
    entry: Procedure | Case
    score: float
    via_pattern_id: str
    edge_weight: float


@dataclass(frozen=True)
class Resonance:
    query_signals: tuple[str, ...] = ()
    patterns: tuple[PatternHit, ...] = ()
    procedures: tuple[NeighbourHit, ...] = ()
    cases: tuple[NeighbourHit, ...] = ()

    @property
    def context(self) -> str:
        """The \"Long-term memory context\" of every diagnosis prompt, or \"\" when nothing resonated."""
        if not self.query_signals or not (self.patterns or self.procedures or self.cases):
            return ""
        lines = ["Cross-memory resonance results:", "Step 1 - standardized STM query signals:"]
        lines += [f"- {signal}" for signal in self.query_signals]
        if self.patterns:
            lines.append("Step 2 - activated patterns:")
            for hit in self.patterns:
                active = "; ".join(coupling.signal for coupling in hit.couplings if coupling.active) or "none"
                lines.append(
                    f"- [{hit.pattern.pattern_id}] {hit.pattern.content} "
                    f"root_cause={hit.pattern.root_cause}; "
                    f"score={hit.score:.3f}, alignment={hit.alignment:.3f}, "
                    f"coverage={hit.coverage:.3f}, active_signals={active}"
                )
        if self.procedures:
            lines.append("Step 3 - propagated procedures:")
            for hit in self.procedures:
                lines.append(
                    f"- [{hit.entry.procedure_id}] {hit.entry.content} "
                    f"(via={hit.via_pattern_id}, edge_weight={hit.edge_weight:.3f}, "
                    f"score={hit.score:.3f}, symptoms={', '.join(hit.entry.symptoms) or 'N/A'})"
                )
        if self.cases:
            lines.append("Step 3 - propagated cases:")
            for hit in self.cases:
                lines.append(
                    f"- [{hit.entry.case_id}] root_cause={hit.entry.root_cause}; content={hit.entry.content} "
                    f"(via={hit.via_pattern_id}, edge_weight={hit.edge_weight:.3f}, "
                    f"score={hit.score:.3f}, symptoms={', '.join(hit.entry.symptoms) or 'N/A'})"
                )
        return "\n".join(lines)


def resonate(
    observables: Sequence[str],
    ltm: LongTermMemory,
    embed: Embed,
    normalize: Normalize,
    signal_threshold: float = SIGNAL_THRESHOLD,
) -> Resonance:
    """Run the three steps."""
    raw = [text.strip() for text in observables if text.strip()]
    if not raw or not ltm.patterns:
        return Resonance()
    query_signals = _dedupe(normalize(raw))[:SIGNAL_TOP_K]
    if not query_signals:
        return Resonance()
    patterns = activate(couple(query_signals, ltm, embed, signal_threshold))
    return Resonance(
        query_signals=tuple(query_signals),
        patterns=patterns,
        procedures=_propagate(
            patterns,
            ltm.procedure_links,
            {procedure.procedure_id: procedure for procedure in ltm.procedures},
            PROCEDURE_THRESHOLD,
            PROCEDURE_TOP_K,
        ),
        cases=_propagate(
            patterns, ltm.case_links, {case.case_id: case for case in ltm.cases}, CASE_THRESHOLD, CASE_TOP_K
        ),
    )


def couple(
    query_signals: Sequence[str], ltm: LongTermMemory, embed: Embed, signal_threshold: float = SIGNAL_THRESHOLD
) -> list[tuple[Pattern, tuple[Coupling, ...]]]:
    """Step 1: every pattern signal against its best-matching query signal."""
    queries = embed(list(query_signals))
    signals = embed([signal for pattern in ltm.patterns for signal in pattern.signals])
    coupled: list[tuple[Pattern, tuple[Coupling, ...]]] = []
    row = 0
    for pattern in ltm.patterns:
        couplings = []
        for signal in pattern.signals:
            scores = [sum(a * b for a, b in zip(query, signals[row], strict=True)) for query in queries]
            best = max(range(len(scores)), key=scores.__getitem__)
            score = scores[best] if scores[best] >= signal_threshold else 0.0
            couplings.append(Coupling(signal=signal, score=score, matched_query_signal=query_signals[best]))
            row += 1
        coupled.append((pattern, tuple(couplings)))
    return coupled


def activate(coupled: Sequence[tuple[Pattern, tuple[Coupling, ...]]]) -> tuple[PatternHit, ...]:
    """Step 2: alignment and coverage into one activation, thresholded, best `PATTERN_TOP_K` kept."""
    hits = []
    for pattern, couplings in coupled:
        active = [coupling.score for coupling in couplings if coupling.active]
        alignment = sum(active) / len(active) if active else 0.0
        coverage = len(active) / max(len(pattern.signals), 1)
        score = ALIGNMENT_WEIGHT * alignment + COVERAGE_WEIGHT * coverage
        if score >= PATTERN_THRESHOLD:
            hits.append(PatternHit(pattern, score, alignment, coverage, couplings))
    return tuple(sorted(hits, key=lambda hit: hit.score, reverse=True)[:PATTERN_TOP_K])


def _propagate(
    patterns: Sequence[PatternHit],
    links: Sequence[Link],
    by_id: dict[str, Procedure] | dict[str, Case],
    threshold: float,
    top_k: int,
) -> tuple[NeighbourHit, ...]:
    """Step 3, for procedures or for cases."""
    activation = {hit.pattern.pattern_id: hit.score for hit in patterns}
    hits = [
        NeighbourHit(by_id[link.target_id], activation[link.pattern_id] * link.weight, link.pattern_id, link.weight)
        for link in links
        if link.pattern_id in activation
        and link.target_id in by_id
        and activation[link.pattern_id] * link.weight >= threshold
    ]
    return tuple(sorted(hits, key=lambda hit: hit.score, reverse=True)[:top_k])


def _dedupe(items: Sequence[str]) -> list[str]:
    kept: list[str] = []
    seen: set[str] = set()
    for item in items:
        text = str(item).strip()
        if text and text.lower() not in seen:
            seen.add(text.lower())
            kept.append(text)
    return kept
