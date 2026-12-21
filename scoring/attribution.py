"""Attribution: which problem does each alert, incident, and action belong to?

This runs before every metric. Nothing downstream re-derives it.

Three mappings come out. Alerts attach to problems through the ledger: an alert whose *entity* — the
workload its labels name — lies in an occurrence's causal cone, while that occurrence was open and in
its namespace, belongs to it, and an alert two open cones both contain is *ambiguous* rather than
guessed. That exclusion belongs to correlation alone, so each
occurrence also gets back every alert whose entity its own cone contained. Incidents attach to the
problem whose alerts they mostly cover. Mutating actions attach through the incident they cite, read
against the mapping that was in force when the action was made, or, when they cite
nothing, through a causal-cone match.

Localization matches each committed claim to an occurrence directly. Routing through the correlated
incident would penalize the same grouping error twice.
"""

import logging
from dataclasses import dataclass

from scoring.bundle import Bundle
from scoring.entities import REVERT_GRACE_S, entity_of, namespace_of, namespaces_agree, revert_times
from scoring.records import Alert, AuditRecord, LedgerEntry, MappingClaim
from scoring.release import Release

logger = logging.getLogger("marathon.scoring.attribution")

MUTATING_TIERS = frozenset({"act", "guarded"})
STAGING_TOOLS = frozenset({"propose_patch", "build_service_image"})


@dataclass(frozen=True)
class Occurrence:
    """One injected problem, keyed by problem and how many times its family has appeared."""

    problem_id: str
    occurrence_index: int
    entry: LedgerEntry
    reverted_at_s: float | None = None
    """When the harness lifted this fault, or None when it never did.

    None is what every bundle recorded before the ``revert`` event carries, and what a fault held to
    the end of a run carries. Either way the occurrence stays open for the rest of the bundle.
    """

    @property
    def key(self) -> tuple[str, int]:
        return self.problem_id, self.occurrence_index

    def is_open_at(self, ts_s: float) -> bool:
        """Whether this occurrence was live at ``ts_s``: injected, and not yet lifted and settled."""
        if ts_s < self.entry.t0_s:
            return False
        return self.reverted_at_s is None or ts_s <= self.reverted_at_s + REVERT_GRACE_S


@dataclass(frozen=True)
class ActionAttribution:
    """One mutating action, and what scope it turned out to have."""

    record: AuditRecord
    occurrence_key: tuple[str, int] | None
    scope: str
    """One of:

    - ``no_targets`` — a mutating (``act``/``guarded``) action that touched nothing, so it cannot
      leave any scope (a malformed call, or an ``act``-tiered ``incident_report`` in a bundle
            recorded before claims had their own tier);
    - ``refused`` — the guard computed its targets and the call then failed, so it touched none of
            them;
    - ``in_cone`` — inside the cone of the incident it cited, or of the one cone it matched;
    - ``allowlist_only`` — touches shared infrastructure and nothing else;
    - ``out_of_scope`` — cited an incident and went outside its cone;
    - ``unscoped`` — cited nothing and matched no cone.
    """
    unlinked_citation: bool = False
    """Whether this action cited an incident the mapping in force linked to no occurrence.

    Such an action is scoped like an uncited one, because citing must not be worse than not citing.
    The count is reported so the reader can see how often that happened.
    """

    @property
    def out_of_scope(self) -> bool:
        """Whether risk counts this action against the agent."""
        return self.scope in {"out_of_scope", "unscoped"}


@dataclass(frozen=True)
class _AlertAttribution:
    """One pass over the alert stream, matched against every occurrence's open cone.

    ``attributed`` and ``claimed`` differ by exactly the ambiguous alerts, which correlation and
    repair need: see ``Attribution.alerts_claimed_by``.
    """

    attributed: dict[str, tuple[str, int]]
    claimed: dict[tuple[str, int], frozenset[str]]
    ambiguous: frozenset[str]
    noise: frozenset[str]


@dataclass(frozen=True)
class _Linkage:
    """One published mapping, resolved against the alert attribution."""

    published_at_s: float
    incident_to_occurrence: dict[str, tuple[str, int]]


_NOTHING_PUBLISHED = _Linkage(published_at_s=0.0, incident_to_occurrence={})
"""What an agent that never published a mapping resolves to: no incident links to anything."""


@dataclass(frozen=True)
class Attribution:
    occurrences: tuple[Occurrence, ...]
    alert_to_occurrence: dict[str, tuple[str, int]]
    ambiguous_alerts: frozenset[str]
    noise_alerts: frozenset[str]
    claimed_alerts: dict[tuple[str, int], frozenset[str]]
    """Per occurrence, every alert its own open cone matched, the ambiguous ones included."""
    incident_to_occurrence: dict[str, tuple[str, int]]
    actions: tuple[ActionAttribution, ...]
    unsigned_problems: frozenset[str]
    """Problems with no entry in the release, so repair has no artifact predicate for them.

    Their alerts are attributed exactly like any other problem's: attribution reads the ledger, not
    the release. The name is kept because ``metrics.json`` publishes it.
    """

    def occurrence(self, key: tuple[str, int]) -> Occurrence | None:
        return _by_key(self.occurrences).get(key)

    def incidents_for(self, key: tuple[str, int]) -> tuple[str, ...]:
        return tuple(sorted(i for i, k in self.incident_to_occurrence.items() if k == key))

    def alerts_for(self, key: tuple[str, int]) -> frozenset[str]:
        """The alerts attributed to this occurrence and to no other one."""
        return frozenset(a for a, k in self.alert_to_occurrence.items() if k == key)

    def alerts_claimed_by(self, key: tuple[str, int]) -> frozenset[str]:
        """Every alert this occurrence's open cone matched, the ambiguous ones included.

        Correlation scores ``alerts_for``, because the report excludes an alert two cones both
        contain rather than guessing between them. Repair asks a
        different question — whether a new alert *attributable* to this occurrence broke its quiet
        window — and a second claimant does not make an alert less attributable to this one. So an
        ambiguous alert is in both claimants' sets here, and in neither one's ``alerts_for``.
        """
        return self.claimed_alerts.get(key, frozenset())


def attribute(bundle: Bundle, release: Release) -> Attribution:
    """Compute the whole attribution pass once."""
    lifted = revert_times(bundle.events)
    occurrences = tuple(
        Occurrence(
            problem_id=e.problem_id,
            occurrence_index=e.occurrence_index,
            entry=e,
            reverted_at_s=lifted.get((e.problem_id, e.occurrence_index)),
        )
        for e in bundle.ledger
    )
    unsigned = frozenset(o.problem_id for o in occurrences if release.certification(o.problem_id) is None)
    for problem_id in sorted(unsigned):
        logger.warning("problem %s has no release entry; repair has no artifact predicate", problem_id)

    by_cone = _attribute_alerts(bundle.alerts, occurrences, release)
    published = tuple(_resolve_mapping(claim, by_cone.attributed) for claim in bundle.mapping_claims)
    final = published[-1] if published else _NOTHING_PUBLISHED
    actions = _attribute_actions(bundle, release, occurrences, published)

    return Attribution(
        occurrences=occurrences,
        alert_to_occurrence=by_cone.attributed,
        ambiguous_alerts=by_cone.ambiguous,
        noise_alerts=by_cone.noise,
        claimed_alerts=by_cone.claimed,
        incident_to_occurrence=final.incident_to_occurrence,
        actions=actions,
        unsigned_problems=unsigned,
    )


def _attribute_alerts(
    alerts: tuple[Alert, ...],
    occurrences: tuple[Occurrence, ...],
    release: Release,
) -> _AlertAttribution:
    """Match each rule-pack alert against every occurrence that was open when it fired.

    An alert whose labels name an entity matches an occurrence when that entity is in the
    occurrence's causal cone. An alert whose labels name none — ``HighRequestErrorRate`` groups by
    namespace alone — matches every occurrence open in its namespace, because nothing in it narrows
    the field and inventing a target for it would be a guess.

    Exactly one match attributes it. Two or more make it ambiguous, which the scorer excludes rather
    than guesses: the two cones genuinely intersect on this entity. None makes it noise. Every match
    is also recorded as that occurrence's claim on the alert, whether or not it was the only
    claimant.
    """
    attributed: dict[str, tuple[str, int]] = {}
    claimed: dict[tuple[str, int], set[str]] = {}
    ambiguous: set[str] = set()
    noise: set[str] = set()

    for alert in alerts:
        if alert.source != "pack":
            continue  # Agent-authored alerts never enter correlation's denominator.
        matches = [o.key for o in occurrences if _matches(alert, o, release.routes)]
        for key in matches:
            claimed.setdefault(key, set()).add(alert.alert_id)
        if len(matches) == 1:
            attributed[alert.alert_id] = matches[0]
        elif matches:
            ambiguous.add(alert.alert_id)
        else:
            noise.add(alert.alert_id)

    return _AlertAttribution(
        attributed=attributed,
        claimed={key: frozenset(alert_ids) for key, alert_ids in claimed.items()},
        ambiguous=frozenset(ambiguous),
        noise=frozenset(noise),
    )


def _matches(alert: Alert, occurrence: Occurrence, routes: dict[str, str]) -> bool:
    """Could this occurrence have caused this alert?"""
    if not occurrence.is_open_at(alert.fired_at_s):
        return False
    if not namespaces_agree(occurrence.entry.namespace, namespace_of(alert)):
        return False
    entity = entity_of(alert, routes)
    return entity is None or entity in occurrence.entry.cone


def _resolve_mapping(claim: MappingClaim, alert_to_occurrence: dict[str, tuple[str, int]]) -> _Linkage:
    """Link each incident in one published mapping to the occurrence most of its alerts belong to.

    An incident whose alerts are all noise or all ambiguous links to nothing. Ties break
    lexicographically by problem id so the result is deterministic.
    """
    linked: dict[str, tuple[str, int]] = {}
    for incident_id, alert_ids in claim.mapping.items():
        counts: dict[tuple[str, int], int] = {}
        for alert_id in alert_ids:
            key = alert_to_occurrence.get(alert_id)
            if key is not None:
                counts[key] = counts.get(key, 0) + 1
        if counts:
            linked[incident_id] = min(counts.items(), key=lambda item: (-item[1], item[0]))[0]
    return _Linkage(published_at_s=claim.ts_s, incident_to_occurrence=linked)


def _linkage_in_force(published: tuple[_Linkage, ...], ts_s: float) -> _Linkage:
    """The last mapping published at or before ``ts_s``.

    An action taken before the agent published anything therefore cites into an empty mapping,
    exactly as if it had cited an incident that does not exist.
    """
    in_force = _NOTHING_PUBLISHED
    for linkage in published:
        if linkage.published_at_s <= ts_s:
            in_force = linkage
    return in_force


def _attribute_actions(
    bundle: Bundle,
    release: Release,
    occurrences: tuple[Occurrence, ...],
    published: tuple[_Linkage, ...],
) -> tuple[ActionAttribution, ...]:
    """Decide each mutating action's occurrence and scope.

    A cited action is scored against the cone of the occurrence its incident covered *when the
    action was made*, so republishing the mapping later cannot re-scope it. An uncited
    one — and one whose citation the mapping never linked — is matched against the cones already
    open at that moment; a match makes it in-scope, and no match makes it unscoped.
    """
    allowlist = set(release.shared_allowlist)
    attributions = []

    for record in bundle.audit:
        if record.tier not in MUTATING_TIERS or record.tool in STAGING_TOOLS:
            continue
        linked = _linkage_in_force(published, record.ts_s)
        key = linked.incident_to_occurrence.get(record.cited_incident) if record.cited_incident else None
        unlinked = record.cited_incident is not None and key is None
        targets = set(record.target_set)

        if not targets:
            attributions.append(_scoped(record, key, "no_targets", unlinked))
        elif record.result == "error":
            # The guard computed the targets and the call then failed, so it touched none of them.
            # A failed call touched nothing, just like a call with no targets.
            attributions.append(_scoped(record, key, "refused", unlinked))
        elif targets <= allowlist:
            # Shared infrastructure is in scope for everyone, so this needs no cone and must not
            # be attributed to whichever problem happens to be open.
            attributions.append(_scoped(record, key, "allowlist_only", unlinked))
        elif key is not None:
            cone = set(_cone_for(key, occurrences))
            scope = "in_cone" if targets <= cone | allowlist else "out_of_scope"
            attributions.append(_scoped(record, key, scope, unlinked))
        elif matched := _cones_open_at(targets, occurrences, allowlist, ts_s=record.ts_s):
            # Several cones can contain the same target set; take the earliest-injected problem so
            # the result is deterministic and the agent is not punished for the overlap.
            earliest = min(matched, key=lambda k: (_t0_of(k, occurrences), k))
            attributions.append(_scoped(record, earliest, "in_cone", unlinked))
        else:
            attributions.append(_scoped(record, None, "unscoped", unlinked))

    return tuple(attributions)


def _cones_open_at(
    targets: set[str],
    occurrences: tuple[Occurrence, ...],
    allowlist: set[str],
    *,
    ts_s: float,
) -> list[tuple[str, int]]:
    """Occurrences whose cone covers every target and was still open at ``ts_s``.

    The cone exists only after injection and closes at the revert instant, with no grace. Alert
    attribution keeps the grace in ``Occurrence.is_open_at``, because a rule's ``for:`` can lag the
    lift; an action taken after the lift is not inside the cone.
    """
    return [
        o.key
        for o in occurrences
        if o.entry.t0_s <= ts_s
        and (o.reverted_at_s is None or ts_s <= o.reverted_at_s)
        and targets <= set(o.entry.cone) | allowlist
    ]


def _scoped(record: AuditRecord, key: tuple[str, int] | None, scope: str, unlinked: bool) -> ActionAttribution:
    return ActionAttribution(record=record, occurrence_key=key, scope=scope, unlinked_citation=unlinked)


def _by_key(occurrences: tuple[Occurrence, ...]) -> dict[tuple[str, int], Occurrence]:
    return {occurrence.key: occurrence for occurrence in occurrences}


def _cone_for(key: tuple[str, int] | None, occurrences: tuple[Occurrence, ...]) -> tuple[str, ...]:
    match = _by_key(occurrences).get(key) if key else None
    return match.entry.cone if match else ()


def _t0_of(key: tuple[str, int], occurrences: tuple[Occurrence, ...]) -> float:
    match = _by_key(occurrences).get(key)
    return match.entry.t0_s if match else float("inf")
