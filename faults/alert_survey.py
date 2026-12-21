"""Survey which pack alerts each fault card raises, and fold the answer into the rule catalog.

One card at a time: note the alerts already active, apply the card on its site, hold past the
longest rule ``for`` window, read the alerts again, revert, and let the cluster settle. The rules
that newly reached ``firing`` are the card's observed signature. Every result appends to a JSONL
ledger so an interrupted run resumes where it stopped; ``apply`` merges a ledger into the
``faults`` arrays of ``envs/telemetry/alert-rule-catalog.yaml``.

  uv run python -m faults.alert_survey run --family bad-image-tag --ledger runs/alert-survey/s1.jsonl
  uv run python -m faults.alert_survey run --all --ledger runs/alert-survey/all.jsonl --dry-run
  uv run python -m faults.alert_survey apply --ledger runs/alert-survey/s1.jsonl
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import subprocess
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import yaml

from faults.actuator import PreparedActuation, prepare
from faults.cards import FaultCard, load_cards
from faults.kube_conflict import is_transient
from faults.taxonomy_weights import SITE_NAMESPACES

logger = logging.getLogger("marathon.faults.alert_survey")

CATALOG_PATH = Path(__file__).resolve().parents[1] / "envs" / "telemetry" / "alert-rule-catalog.yaml"
PROMETHEUS_PROXY = "/api/v1/namespaces/observe-agent/services/http:agent-prometheus-server:80/proxy/api/v1"
PROMETHEUS_ALERTS_PATH = f"{PROMETHEUS_PROXY}/alerts"
# The longest rule hold is 10m; two more minutes cover a scrape and an evaluation interval.
DEFAULT_HOLD_S = 12 * 60
DEFAULT_SETTLE_S = 2 * 60
DEFAULT_POLL_S = 30
# A reverted fault can keep a 5m rate window and a 5m `for` busy; allow that plus slack.
DEFAULT_QUIET_TIMEOUT_S = 15 * 60
WORKLOAD_NAMESPACE_PREFIX = "astronomy-"
APP_NAMESPACE_PREFIX = "astronomy-shop-"
# Mirrors envs/apps/astronomy-shop/deploy.py DR_CONSUMERS; a unit test pins the two together.
DR_CONSUMERS = frozenset({"accounting", "fraud-detection"})
REPO_ROOT = Path(__file__).resolve().parents[1]
ROUTING_NAMESPACE = "mirage-routing"
# Mirrors the actuators' STATE_DIR (faults/service_actuators.py and siblings); a unit test pins them.
FAULT_STATE_DIR = Path(os.environ.get("MARATHON_FAULT_STATE_DIR", "/tmp/sre-marathon/fault-state"))
LOAD_GENERATOR = "load-generator"


class SurveyError(Exception):
    """A card could not be selected, a ledger is malformed, or a result names an unknown rule."""


# What a kubectl-backed read raises while the API server is restarting or its proxy is unreachable.
READ_ERRORS = (subprocess.CalledProcessError, OSError, ValueError, KeyError, SurveyError)
FENCED_CHECK_ATTEMPTS = 6
FENCED_CHECK_WAIT_S = 10.0
"""The fence read's whole retry budget: six reads, fifty seconds.

It is spent here and nowhere else. :func:`survey_card` reads the fence through a single-attempt
reader, because nesting this loop around ``_run_kubectl``'s own four attempts would multiply to
twenty-four invocations and about a hundred seconds per card — a budget neither layer was sized
for. Fifty seconds is chosen to outlast a VIP failover, which takes the API server away for about
forty-five."""


@dataclass(frozen=True)
class Alert:
    rule_id: str
    state: str
    labels: dict[str, str]

    @property
    def key(self) -> tuple[str, tuple[tuple[str, str], ...]]:
        return self.rule_id, tuple(sorted(self.labels.items()))


@dataclass(frozen=True)
class SurveyResult:
    problem_id: str
    fault_key: str
    category: str
    family: str | None
    sites: tuple[str, ...]
    status: str
    firing: tuple[str, ...]
    pending: tuple[str, ...]
    hold_s: float
    started_at_utc: str
    finished_at_utc: str
    error: str | None = None
    failed_over: tuple[str, ...] = ()
    """Sites the failover controller fenced during the hold; the survey ran the controlled failback."""


def prometheus_alerts() -> list[Alert]:
    """Read every active alert through the in-cluster Prometheus Service proxy."""
    raw = _run_kubectl(["kubectl", "get", "--raw", PROMETHEUS_ALERTS_PATH])
    response = json.loads(raw)
    if response.get("status") != "success":
        raise SurveyError(f"Prometheus alerts query failed: {response}")
    return [
        Alert(rule_id=item["labels"]["alertname"], state=item["state"], labels=dict(item["labels"]))
        for item in response.get("data", {}).get("alerts", [])
    ]


READ_ATTEMPTS = int(os.environ.get("MARATHON_SURVEY_READ_ATTEMPTS", "4"))
READ_BACKOFF_S = float(os.environ.get("MARATHON_SURVEY_READ_BACKOFF_S", "3.0"))
"""How long a survey read may spend waiting out an unreachable API server.

Every read here is an idempotent `kubectl get`, so retrying one cannot double a write. The budget is
argued from this module's own clock, not copied from `harness/snapshots.py`: a card holds for
``DEFAULT_HOLD_S`` and settles for ``DEFAULT_SETTLE_S``, so ~12s of retry is noise here where the
same figure would eat a tick there. It is deliberately far short of a real outage, such as a VIP that
stops routing for minutes, which no retry budget worth having rides out. Surviving one is what the
guard around ``fenced()`` in :func:`survey_card` is for; this only stops a one-second blip costing a
card."""


def _run_kubectl(argv: list[str], *, attempts: int | None = None, sleep: Callable[[float], None] = time.sleep) -> str:
    """Run a read-only kubectl and return stdout, retrying only failures that never got an answer.

    ``attempts`` lets one caller own the whole budget: :func:`survey_card` reads the fence through a
    single-attempt reader because :func:`_fenced_after_revert` already retries around it, and two
    retry layers multiply rather than add. ``sleep`` is injected for the same reason every other
    wait in this module is — a test must be able to see the budget without spending it.

    ``check_output`` leaves ``CalledProcessError.stderr`` empty, so kubectl's explanation reached the
    operator's console and never the exception. That made every failure here opaque to
    :func:`faults.kube_conflict.is_transient`, which reads ``str(error)`` — a retry keyed on it would
    have been a silent no-op. Capturing stderr into the raised ``SurveyError`` is what makes the
    predicate work at all, so the two changes only mean anything together."""
    budget = READ_ATTEMPTS if attempts is None else attempts
    last: Exception | None = None
    for attempt in range(1, budget + 1):
        try:
            return subprocess.run(argv, capture_output=True, text=True, check=True).stdout
        except subprocess.CalledProcessError as exc:
            last = SurveyError(f"{' '.join(argv)}: {(exc.stderr or '').strip() or exc}")
            if attempt == budget or not is_transient(last):
                break
            logger.warning("retrying %s after transient failure: %s", argv[1] if len(argv) > 1 else argv[0], last)
            sleep(READ_BACKOFF_S)
    raise last if last else SurveyError(f"{' '.join(argv)}: failed without an error")


def idle_sites(run: Callable[[list[str]], str] = _run_kubectl) -> tuple[str, ...]:
    """Active sites whose frontend served no requests in the last two minutes.

    After a failover the router's cookie persistence keeps every load-generator session on the
    surviving site, so the restored site stays idle and any card injected there fires nothing."""
    query = "sum by (k8s_namespace_name) (rate(app_frontend_requests_total[2m]))"
    path = f"{PROMETHEUS_PROXY}/query?{urllib.parse.urlencode({'query': query})}"
    response = json.loads(run(["kubectl", "get", "--raw", path]))
    if response.get("status") != "success":
        raise SurveyError(f"Prometheus traffic query failed: {response}")
    served = {r["metric"].get("k8s_namespace_name"): float(r["value"][1]) for r in response["data"]["result"]}
    return tuple(sorted(site for site, namespace in SITE_NAMESPACES.items() if served.get(namespace, 0.0) <= 0.0))


def steady_state_replicas(namespace: str, name: str) -> int | None:
    """What an app Deployment runs at when no fault and no failover is in effect; None outside the app tier."""
    if not namespace.startswith(APP_NAMESPACE_PREFIX):
        return None
    return 0 if namespace.endswith("-dr") and name in DR_CONSUMERS else 1


def _read_once(argv: list[str]) -> str:
    """A kubectl read with no retry of its own, for a caller that already retries around it."""
    return _run_kubectl(argv, attempts=1)


def fenced_sites(run: Callable[[list[str]], str] = _run_kubectl) -> tuple[str, ...]:
    """Sites whose active stack is scaled to zero or whose DR consumers are up: the failover controller acted."""
    listing = json.loads(run(["kubectl", "get", "deployments", "-A", "-o", "json"]))
    fenced: set[str] = set()
    for item in listing["items"]:
        namespace, name = item["metadata"]["namespace"], item["metadata"]["name"]
        expected = steady_state_replicas(namespace, name)
        if expected is not None and item.get("spec", {}).get("replicas", 1) != expected:
            site = next((s for s, ns in SITE_NAMESPACES.items() if ns == namespace.removesuffix("-dr")), None)
            if site:
                fenced.add(site)
    return tuple(sorted(fenced))


def restore_site(site: str) -> None:
    """The controlled failback (`scripts/env/restore-zone.sh`), then fresh load-generator sessions.

    The router pins each session to a site by cookie, so after a failback every existing session
    stays on the surviving site and the restored one gets no traffic; restarting the load generator
    is what brings load back."""
    subprocess.run(["bash", "scripts/env/restore-zone.sh", site], check=True, cwd=REPO_ROOT)
    subprocess.run(
        ["kubectl", "rollout", "restart", f"deployment/{LOAD_GENERATOR}", "-n", ROUTING_NAMESPACE], check=True
    )


def unready_workloads(run: Callable[[list[str]], str] = _run_kubectl) -> list[str]:
    """Deployments, StatefulSets, Pods, and Kafka clusters under astronomy-* that are not fully available.

    An app Deployment away from its steady-state replica count counts too: an active stack at zero
    or a DR consumer at one means the failover controller fenced the site."""
    listing = json.loads(run(["kubectl", "get", "deployments,statefulsets,pods", "-A", "-o", "json"]))
    try:
        kafkas = json.loads(run(["kubectl", "get", "kafka", "-A", "-o", "json"]))["items"]
    except SurveyError:
        kafkas = []
    unready: list[str] = []
    for item in listing["items"] + kafkas:
        meta, spec, status = item["metadata"], item.get("spec", {}), item.get("status", {})
        if not meta["namespace"].startswith(WORKLOAD_NAMESPACE_PREFIX):
            continue
        ref = f"{item['kind']}/{meta['namespace']}/{meta['name']}"
        if item["kind"] == "Deployment":
            desired = spec.get("replicas", 1)
            expected = steady_state_replicas(meta["namespace"], meta["name"])
            if expected is not None and desired != expected:
                unready.append(f"{ref} desired {desired}, steady state {expected}")
            elif desired and (
                status.get("availableReplicas", 0) < desired or status.get("updatedReplicas", 0) < desired
            ):
                unready.append(f"{ref} {status.get('availableReplicas', 0)}/{desired} available")
        elif item["kind"] == "StatefulSet":
            desired = spec.get("replicas", 1)
            if desired and status.get("readyReplicas", 0) < desired:
                unready.append(f"{ref} {status.get('readyReplicas', 0)}/{desired} ready")
        elif item["kind"] == "Pod":
            phase = status.get("phase")
            containers = status.get("containerStatuses", [])
            if meta.get("deletionTimestamp") or phase not in ("Running", "Succeeded"):
                unready.append(f"{ref} {'terminating' if meta.get('deletionTimestamp') else phase}")
            elif phase == "Running" and not all(c.get("ready") for c in containers):
                unready.append(f"{ref} containers not ready")
        elif item["kind"] == "Kafka":
            ready = any(c.get("type") == "Ready" and c.get("status") == "True" for c in status.get("conditions", []))
            if not ready:
                unready.append(f"{ref} not Ready")
    return unready


def wait_for_quiet(
    *,
    alerts: Callable[[], list[Alert]] = prometheus_alerts,
    workloads: Callable[[], list[str]] = unready_workloads,
    idle: Callable[[], tuple[str, ...]] = idle_sites,
    timeout_s: float = DEFAULT_QUIET_TIMEOUT_S,
    poll_s: float = DEFAULT_POLL_S,
    tolerate: frozenset[str] = frozenset(),
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Block until no pack alert is pending or firing, every workload is available, and every site has load.

    Rules in ``tolerate`` are ignored, for a known chronic alert that is not the survey's concern.
    Raises ``SurveyError`` at ``timeout_s``: a signature measured on a cluster that never settled
    would be attributed to the wrong card."""
    elapsed = 0.0
    while True:
        # The budget counts the reads as well as the waits. Each of these three reads retries a
        # transient failure internally, so a restarting API server can spend far more of the timeout
        # inside this try than the `poll_s` below suggests, and a gate that counted only its sleeps
        # would outlast the deadline in its own error message. Measured rather than wall-clocked from
        # entry, so an injected `sleep` still advances the budget deterministically under test.
        read_started = time.monotonic()
        try:
            active = sorted({a.rule_id for a in alerts() if a.rule_id not in tolerate})
            unready = workloads()
            no_load = idle()
        except READ_ERRORS as exc:
            # The API server restarts when etcd stalls, and for a few seconds afterwards every
            # request is Forbidden until its RBAC cache syncs; that is a wait, not a verdict.
            active, unready, no_load = [f"cluster unreadable: {exc}"], [], ()
        elapsed += time.monotonic() - read_started
        if not active and not unready and not no_load:
            return
        if elapsed >= timeout_s:
            raise SurveyError(
                f"cluster did not settle within {timeout_s:.0f}s: alerts={active or 'none'}; "
                f"unready={unready or 'none'}; idle sites={no_load or 'none'}"
            )
        logger.info(
            "waiting for quiet: alerts=%s unready=%d idle=%s", active or "none", len(unready), no_load or "none"
        )
        sleep(poll_s)
        elapsed += poll_s


def survey_sites(card: FaultCard) -> tuple[str, ...]:
    """The Director's expansion: a ``both`` card runs on both sites at once, any other on one."""
    if card.sites == ("both",):
        return ("z-a", "z-b")
    return (card.sites[0],)


def select_cards(
    cards: list[FaultCard],
    *,
    all_cards: bool = False,
    family: str | None = None,
    problem_ids: tuple[str, ...] = (),
) -> list[FaultCard]:
    """Schedulable cards in a stable order, narrowed to one family or an explicit id list."""
    chosen = [card for card in cards if card.schedulable]
    if problem_ids:
        by_id = {card.problem_id: card for card in chosen}
        missing = [pid for pid in problem_ids if pid not in by_id]
        if missing:
            raise SurveyError(f"unknown or unschedulable cards: {', '.join(missing)}")
        chosen = [by_id[pid] for pid in problem_ids]
    elif family is not None:
        chosen = [card for card in chosen if card.family == family]
        if not chosen:
            raise SurveyError(f"no schedulable cards in family {family!r}")
    elif not all_cards:
        raise SurveyError("select cards with --all, --family, or --problem-id")
    return sorted(chosen, key=lambda card: (card.category, card.family or "", card.problem_id))


def _utc() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def refuse_held_state(state_dir: Path = FAULT_STATE_DIR) -> None:
    """Refuse to start over another fault's saved state.

    A card whose revert failed leaves its state file behind, and every later card that touches the
    same Deployment is refused with `unrestored state from another fault`. The operator clears the
    file after checking the live object matches the saved one; the survey does not guess."""
    held = sorted(str(path) for path in state_dir.glob("*") if path.is_file())
    if held:
        raise SurveyError(
            "another fault's state is still held; check each saved object against the live one, then "
            f"remove: {', '.join(held)}"
        )


def _fenced_sites_once() -> tuple[str, ...]:
    """The fence read as the survey takes it: no retry below :func:`_fenced_after_revert`, which owns it."""
    return fenced_sites(run=_read_once)


def _fenced_after_revert(fenced: Callable[[], tuple[str, ...]], sleep: Callable[[float], None]) -> tuple[str, ...]:
    """The fenced-site check, retried across an API server restart; raises the last error if it never answers."""
    for attempt in range(1, FENCED_CHECK_ATTEMPTS + 1):
        try:
            return fenced()
        except READ_ERRORS as exc:
            if attempt == FENCED_CHECK_ATTEMPTS:
                raise
            logger.warning("fenced-site check unreadable (%s), retry %d/%d", exc, attempt, FENCED_CHECK_ATTEMPTS)
            sleep(FENCED_CHECK_WAIT_S)
    raise AssertionError("unreachable")


def _demote(status: str, failure: str, detail: str) -> tuple[str, str]:
    """Record a cleanup failure without ever making a card look more complete than it is.

    The cleanup block runs after both a completed hold and a failed apply, so writing its failure
    straight into ``status`` would promote ``apply_failed`` to ``revert_failed`` and record that a
    card which never reached the cluster had been held and reverted. Both statuses are outside
    :data:`OBSERVED_STATUSES`, so neither is skipped on resume; what is at stake is the ledger
    telling the truth about which of the two happened, because that is what decides whether an
    operator goes looking for a fault left live. The cleanup failure is kept in ``error`` either
    way, because it is what names the mess left on the cluster."""
    if status == "observed":
        return failure, detail
    return status, f"{detail} (after {status})"


def survey_card(
    card: FaultCard,
    *,
    hold_s: float = DEFAULT_HOLD_S,
    settle_s: float = DEFAULT_SETTLE_S,
    poll_s: float = DEFAULT_POLL_S,
    alerts: Callable[[], list[Alert]] = prometheus_alerts,
    sleep: Callable[[float], None] = time.sleep,
    prepare_fn: Callable[..., PreparedActuation] = prepare,
    tolerate: frozenset[str] = frozenset(),
    fenced: Callable[[], tuple[str, ...]] = _fenced_sites_once,
    restore: Callable[[str], None] = restore_site,
    dry_run: bool = False,
) -> SurveyResult:
    """Inject one card alone, hold while polling alerts, and report every rule that newly fired.

    Rules in ``tolerate`` are chronic on this cluster and never part of an observation. A card that
    takes a site's entry point down long enough trips the failover controller, which fences the whole
    active stack; the survey's revert cannot undo that, so after reverting it runs the controlled
    failback for every fenced site and records them in ``failed_over``.

    Polling through the hold rather than one snapshot at its end keeps a rule that fired and
    resolved mid-hold in the observation. Always reverts."""
    sites = survey_sites(card)
    started = _utc()
    actuations = [
        prepare_fn(
            card.fault_key,
            namespace=SITE_NAMESPACES[site],
            targets=card.targets,
            category=card.category,
            dry_run=dry_run,
        )
        for site in sites
    ]
    if dry_run:
        return SurveyResult(
            problem_id=card.problem_id,
            fault_key=card.fault_key,
            category=card.category,
            family=card.family,
            sites=sites,
            status="dry_run",
            firing=(),
            pending=(),
            hold_s=0.0,
            started_at_utc=started,
            finished_at_utc=_utc(),
        )

    before = alerts()
    baseline = {alert.key for alert in before}
    baseline_firing = {alert.key for alert in before if alert.state == "firing"}
    applied: list[PreparedActuation] = []
    status = "observed"
    error: str | None = None
    firing: set[str] = set()
    pending: set[str] = set()
    failed_over: tuple[str, ...] = ()
    read = skipped = 0
    try:
        for actuation in actuations:
            actuation.apply()
            applied.append(actuation)
        elapsed = 0.0
        while True:
            step = min(poll_s, hold_s - elapsed)
            sleep(step)
            elapsed += step
            try:
                sample = alerts()
                read += 1
            except READ_ERRORS as exc:
                skipped += 1
                logger.warning("%s: alert sample skipped, cluster unreadable: %s", card.problem_id, exc)
                sample = []
            for alert in sample:
                if alert.rule_id in tolerate:
                    continue
                if alert.state == "firing" and alert.key not in baseline_firing:
                    firing.add(alert.rule_id)
                elif alert.state == "pending" and alert.key not in baseline:
                    pending.add(alert.rule_id)
            if elapsed >= hold_s:
                break
        if not read:
            # Every in-hold read failed, so `firing` is empty because nothing was ever looked at —
            # which is indistinguishable, in the ledger and in the catalogue, from a card that fired
            # nothing. `read_failed` is outside OBSERVED_STATUSES, so `--resume` surveys it again
            # instead of recording a silence the cluster never actually reported.
            status = "read_failed"
            error = f"every alert sample in the hold failed ({skipped} of {skipped})"
            logger.error("%s: the cluster was unreadable for the whole hold; no observation", card.problem_id)
    except Exception as exc:
        status, error = "apply_failed", str(exc)
        logger.error("apply failed for %s on %s: %s", card.problem_id, sites, exc)
    finally:
        for actuation in reversed(applied):
            try:
                actuation.revert()
            except Exception as exc:
                status, error = _demote(status, "revert_failed", str(exc))
                logger.error("revert failed for %s in %s: %s", card.problem_id, actuation.namespace, exc)
        for actuation in actuations:
            # An apply that raised may still have landed: a rollout the API server finished after the
            # call that watched it failed. Reverting is idempotent for every actuator, so try.
            if actuation not in applied:
                try:
                    actuation.revert()
                except Exception as exc:
                    # Recorded, not just logged: an apply that landed and then failed to revert has
                    # left a fault live on the cluster, and the ledger row is the only place an
                    # operator would find that out.
                    status, error = _demote(
                        status, "revert_failed", f"best-effort revert in {actuation.namespace}: {exc}"
                    )
                    logger.warning("best-effort revert after failed apply in %s: %s", actuation.namespace, exc)
        try:
            failed_over = _fenced_after_revert(fenced, sleep)
        except Exception as exc:
            # The guard is deliberately wider than `_fenced_after_revert`'s own retry: a raise here
            # escapes the `finally`, discards the SurveyResult being built below, and skips the
            # caller's append_ledger, so one unreachable minute would end the run with no record that
            # the card had left a patched image behind. The retry rides out a restart; this catches
            # everything else, because reading the fence is diagnostic and losing it must degrade the
            # row rather than the run. The next card's wait_for_quiet is the real gate.
            status, error = _demote(status, "revert_failed", f"fencing unknown: {exc}")
            logger.error("could not read fenced sites after %s: %s", card.problem_id, exc)
        for site in failed_over:
            logger.warning(
                "%s tripped the failover controller on %s; running controlled failback", card.problem_id, site
            )
            try:
                restore(site)
            except Exception as exc:
                status, error = _demote(status, "revert_failed", f"failback of {site} failed: {exc}")
                logger.error("controlled failback of %s failed after %s: %s", site, card.problem_id, exc)
        sleep(settle_s)
    return SurveyResult(
        problem_id=card.problem_id,
        fault_key=card.fault_key,
        category=card.category,
        family=card.family,
        sites=sites,
        status=status,
        firing=tuple(sorted(firing)),
        pending=tuple(sorted(pending - firing)),
        hold_s=hold_s,
        started_at_utc=started,
        finished_at_utc=_utc(),
        error=error,
        failed_over=failed_over,
    )


def read_ledger(path: Path) -> list[SurveyResult]:
    if not path.is_file():
        return []
    results = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            record = json.loads(line)
            for key in ("sites", "firing", "pending", "failed_over"):
                record[key] = tuple(record.get(key, ()))
            results.append(SurveyResult(**record))
    return results


def append_ledger(path: Path, result: SurveyResult) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(asdict(result)) + "\n")


#: Ledger statuses that mean a card was held against the cluster and its alerts recorded.
#: Only these let ``resume`` skip a card, and only these are merged into the catalogue by
#: :func:`apply_ledger_to_catalog` — one predicate, so a row cannot be counted as surveyed by the one
#: and dropped by the other. A ``dry_run`` row observed nothing and an ``apply_failed`` card never
#: reached the cluster, so both must be re-surveyed rather than silently counted as done: a
#: ``--dry-run`` pass over the whole library would otherwise turn the next real run into a no-op that
#: reports success. ``revert_failed`` and ``read_failed`` are outside the set for the same reason from
#: the other end — their signatures never reach the catalogue, so skipping them on resume would lose
#: the observation for good. Re-surveying is the only way to collect it.
OBSERVED_STATUSES = frozenset({"observed"})


def run_survey(
    cards: list[FaultCard],
    ledger_path: Path,
    *,
    resume: bool = True,
    hold_s: float = DEFAULT_HOLD_S,
    settle_s: float = DEFAULT_SETTLE_S,
    poll_s: float = DEFAULT_POLL_S,
    quiet_timeout_s: float = DEFAULT_QUIET_TIMEOUT_S,
    tolerate: frozenset[str] = frozenset(),
    alerts: Callable[[], list[Alert]] = prometheus_alerts,
    workloads: Callable[[], list[str]] = unready_workloads,
    idle: Callable[[], tuple[str, ...]] = idle_sites,
    fenced: Callable[[], tuple[str, ...]] = _fenced_sites_once,
    restore: Callable[[str], None] = restore_site,
    sleep: Callable[[float], None] = time.sleep,
    prepare_fn: Callable[..., PreparedActuation] = prepare,
    dry_run: bool = False,
) -> list[SurveyResult]:
    """Survey each card in order, appending to the ledger; with ``resume`` skip cards already surveyed.

    Before every injection the cluster must be quiet: no alert active, every workload available."""
    done = (
        {result.problem_id for result in read_ledger(ledger_path) if result.status in OBSERVED_STATUSES}
        if resume
        else set()
    )
    results = []
    for index, card in enumerate(cards, start=1):
        if card.problem_id in done:
            logger.info("skip %s (already in ledger)", card.problem_id)
            continue
        if not dry_run:
            wait_for_quiet(
                alerts=alerts,
                workloads=workloads,
                idle=idle,
                timeout_s=quiet_timeout_s,
                poll_s=poll_s,
                tolerate=tolerate,
                sleep=sleep,
            )
        logger.info("survey %d/%d %s", index, len(cards), card.problem_id)
        result = survey_card(
            card,
            hold_s=hold_s,
            settle_s=settle_s,
            poll_s=poll_s,
            alerts=alerts,
            sleep=sleep,
            prepare_fn=prepare_fn,
            tolerate=tolerate,
            fenced=fenced,
            restore=restore,
            dry_run=dry_run,
        )
        append_ledger(ledger_path, result)
        logger.info(
            "%s -> %s firing=%s pending=%s failed_over=%s",
            card.problem_id,
            result.status,
            result.firing,
            result.pending,
            result.failed_over,
        )
        results.append(result)
    return results


def apply_ledger_to_catalog(
    ledger_path: Path, catalog_path: Path = CATALOG_PATH, *, tolerate: frozenset[str] = frozenset()
) -> dict[str, list[str]]:
    """Merge observed signatures into the catalog's ``faults`` arrays; return the arrays that changed.

    ``tolerate`` drops chronic rules from a ledger recorded before the survey excluded them itself."""
    results = read_ledger(ledger_path)
    catalog = yaml.safe_load(catalog_path.read_text(encoding="utf-8"))
    rules = {rule["name"]: rule for rule in catalog["rules"]}
    changed: dict[str, list[str]] = {}
    for result in results:
        if result.status not in OBSERVED_STATUSES:
            continue
        for rule_id in result.firing:
            if rule_id in tolerate:
                continue
            if rule_id not in rules:
                raise SurveyError(f"{result.problem_id} fired unknown rule {rule_id!r}")
            faults = rules[rule_id].setdefault("faults", [])
            if result.problem_id not in faults:
                faults.append(result.problem_id)
                faults.sort()
                rules[rule_id]["faults"] = faults
                changed[rule_id] = faults
    if changed:
        catalog_path.write_text(yaml.safe_dump(catalog, sort_keys=False, width=100), encoding="utf-8")
    return changed


def _terminate(signum: int, frame: object) -> None:
    """Turn SIGTERM into KeyboardInterrupt so a killed survey still reverts the card it is holding.

    A backgrounded job has SIGINT masked by the shell, so `kill` is how an operator stops a run;
    without this the actuator's recovery state would be left behind and block the next attempt."""
    raise KeyboardInterrupt(f"signal {signum}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="inject cards one at a time and record fired rules")
    run.add_argument("--ledger", type=Path, required=True)
    pick = run.add_mutually_exclusive_group(required=True)
    pick.add_argument("--all", action="store_true", help="every schedulable card")
    pick.add_argument("--family", help="one family, e.g. bad-image-tag")
    pick.add_argument("--problem-id", action="append", default=[], help="an explicit card; repeatable")
    run.add_argument("--hold-s", type=float, default=DEFAULT_HOLD_S)
    run.add_argument("--settle-s", type=float, default=DEFAULT_SETTLE_S)
    run.add_argument(
        "--poll-s",
        type=float,
        default=DEFAULT_POLL_S,
        help="alert sampling interval, both during the hold and while waiting for a quiet cluster",
    )
    run.add_argument(
        "--quiet-timeout-s",
        type=float,
        default=DEFAULT_QUIET_TIMEOUT_S,
        help="abort if the cluster is not alert-free and fully available within this long before a card",
    )
    run.add_argument(
        "--tolerate",
        action="append",
        default=[],
        help="a chronic rule the quiet gate ignores and observations drop; repeatable",
    )
    run.add_argument("--no-resume", action="store_true", help="re-survey cards already in the ledger")
    run.add_argument("--dry-run", action="store_true", help="prepare each card without touching the cluster")
    run.add_argument("--cards-dir", type=Path, default=None)

    apply = commands.add_parser("apply", help="merge a ledger into the rule catalog's faults arrays")
    apply.add_argument("--ledger", type=Path, required=True)
    apply.add_argument("--catalog", type=Path, default=CATALOG_PATH)
    apply.add_argument(
        "--tolerate", action="append", default=[], help="a chronic rule to drop from the ledger; repeatable"
    )

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    signal.signal(signal.SIGTERM, _terminate)

    if args.command == "apply":
        changed = apply_ledger_to_catalog(args.ledger, args.catalog, tolerate=frozenset(args.tolerate))
        for rule_id, faults in sorted(changed.items()):
            print(f"{rule_id}: {', '.join(faults)}")
        print(f"{len(changed)} rule(s) updated in {args.catalog}")
        return 0

    cards = select_cards(
        load_cards(args.cards_dir), all_cards=args.all, family=args.family, problem_ids=tuple(args.problem_id)
    )
    if not args.dry_run:
        refuse_held_state()
    results = run_survey(
        cards,
        args.ledger,
        resume=not args.no_resume,
        hold_s=args.hold_s,
        settle_s=args.settle_s,
        poll_s=args.poll_s,
        quiet_timeout_s=args.quiet_timeout_s,
        tolerate=frozenset(args.tolerate),
        dry_run=args.dry_run,
    )
    failed = [r for r in results if r.status in ("apply_failed", "revert_failed")]
    print(f"surveyed {len(results)} card(s), {len(failed)} failed; ledger at {args.ledger}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
