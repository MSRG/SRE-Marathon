"""Inject and revert every card of a problem library against a live cluster, and record what happened.

This answers one question the unit suite cannot: does each card's actuator actually work on a real
cluster, and does anybody notice? It runs no agent and spends no model budget — it is actuator
validation, not evaluation.

**The admission rule.** A candidate row joins its library when, and only when, the sweep
records all four of: the fault injected; a symptom appeared, either the row's own probe reading
``red`` or a pack alert of this application firing within the symptom window; the revert succeeded;
and the site came back — every deployment ready and the probe green again inside the health
timeout. A card that fails any of the four is a finding, kept in the sweep's record with its
reason, and stays ``schedulable: false``.

**Why the health gate.** A failed revert leaves its deployment mutated, and `_preflight` then
correctly refuses every later card touching it. A card that leaves the site unhealthy therefore stops
the sweep instead of poisoning every card after it.

Usage:

  uv run python scripts/sweep_cards.py --out runs/card-sweep.jsonl
  uv run python scripts/sweep_cards.py --namespace online-boutique-a \
      --library harness/configs/problems/library-ob.yaml --probe-url http://127.0.0.1:8090 \
      --alert-prefix OB --candidates --admit --out runs/card-sweep-ob/sweep.jsonl --budget-s 14400
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402 — after the path insert, like the sibling scripts

from harness.config import ProbeSpec, probe_spec  # noqa: E402
from harness.probes import check  # noqa: E402

LIBRARY = Path("harness/configs/problems/library-as.yaml")
STATE_DIR = Path("/tmp/sre-marathon/fault-state")
SETTLE_S = 20.0
"""Given to the cluster after a revert before its health is judged, so a rollout that is merely in
progress is not mistaken for one that failed."""
POLL_S = 5.0
"""How often the symptom window asks the probe and the alert API."""
MIN_TRAFFIC_RPS = 0.2
"""The workload driver's floor. A card measured against a storefront nobody is calling proves
nothing: no journey means the probe cannot read red, and no traffic means no rate-based alert."""


def _deployments(namespace: str) -> list[dict]:
    out = subprocess.run(
        ["kubectl", "-n", namespace, "get", "deploy", "-o", "json"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return json.loads(out)["items"]


def _held_at_zero(namespace: str) -> frozenset[str]:
    """The deployments the site itself parks at zero, read once before the first card is injected.

    `envs/apps/astronomy-shop/deploy.py` scales `DR_CONSUMERS` — accounting and fraud-detection — to zero in
    every `role == "dr"` namespace, and `failback.py` puts them back there after a failback. Reading
    those as never-ready put `ready == total` out of reach in a DR namespace: the sweep burned the
    whole `--health-timeout-s` and exited 2 with "refusing to start" against a site that was
    perfectly healthy. Reading the set once, before anything is injected, is what keeps this check's
    real target a failure — a deployment a card scaled away and failed to restore was not at zero
    when the sweep began, so it is not in the set.
    """
    return frozenset(d["metadata"]["name"] for d in _deployments(namespace) if (d["spec"].get("replicas") or 0) == 0)


def _deployments_ready(namespace: str, held_at_zero: frozenset[str]) -> tuple[int, int]:
    """Count deployments that are both fully ready *and* able to create pods.

    Readiness alone is not enough. A Deployment whose template was left broken — referencing a
    ServiceAccount that no longer exists, say — keeps its old ReplicaSet's pod Running and Ready, so
    `readyReplicas` equals `replicas` and it reads as healthy, while its new ReplicaSet cannot create
    a single pod. `ReplicaFailure` is the condition that is true the whole time.

    A deployment scaled to zero is the same trap read the other way: `readyReplicas` is absent and
    `replicas` is 0, so the equality holds and a site with no pods at all reads as fully healthy. A
    zero therefore counts as ready only for the deployments in `held_at_zero`, which the site was
    already parking there before the sweep began. Any other zero is what it always was: a card
    scaled the deployment away — `scale-pods-to-zero` restores its saved replica count — and its
    revert did not finish.
    """
    items = _deployments(namespace)
    ready = 0
    for deployment in items:
        status = deployment.get("status", {})
        wanted = deployment["spec"].get("replicas") or 0
        if wanted == 0:
            if deployment["metadata"]["name"] in held_at_zero:
                ready += 1
            continue
        if (status.get("readyReplicas") or 0) != wanted:
            continue
        conditions = status.get("conditions") or []
        if any(c.get("type") == "ReplicaFailure" and c.get("status") == "True" for c in conditions):
            continue
        ready += 1
    return ready, len(items)


def workload_of(pod: str) -> str:
    """The Deployment or StatefulSet a pod belongs to, from its name alone.

    A ReplicaSet's pod is ``<workload>-<replicaset hash>-<pod hash>`` and a StatefulSet's is
    ``<workload>-<ordinal>``, and both forms are what the workload alerts carry instead of a
    deployment label.
    """
    head, _, tail = pod.rpartition("-")
    if not head:
        return pod
    # A StatefulSet ordinal is short; a ReplicaSet's pod hash is five characters from an alphabet
    # that includes seven digits, so `frontend-7d9c4b6f8d-24567` is all digits and is not an ordinal.
    if tail.isdecimal() and len(tail) <= 3:
        return head
    stem, _, _ = head.rpartition("-")
    return stem or head


class Watch:
    """The two live signals a sweep reads: this application's firing alerts, and its traffic."""

    def __init__(self, prometheus_url: str, namespace: str, prefix: str, skip: str) -> None:
        self.prometheus_url = prometheus_url.rstrip("/")
        self.namespace = namespace
        self.prefix = prefix
        self.skip = re.compile(skip) if skip else None

    def _query(self, path: str, params: dict[str, str]) -> dict:
        url = f"{self.prometheus_url}{path}?{urllib.parse.urlencode(params)}"
        with urllib.request.urlopen(url, timeout=15.0) as response:
            return json.loads(response.read())

    def alerts(self) -> frozenset[tuple[str, str]]:
        """This application's pack alerts firing in its namespace, as (rule, deployment) pairs.

        The deployment is what makes an alert evidence about one card rather than about the
        namespace. A sweep injects one fault at a time, but the previous card's alerts are still
        firing when the next one starts — `OBPodContainerRestarting` counts restarts over ten
        minutes and is never quiet during a sweep — so a rule name alone credits a card with its
        predecessor's tail.

        An alert that names no deployment is dropped rather than guessed at. A Prometheus that
        cannot be reached answers with nothing rather than raising: an alert read is one of two
        symptom signals, and losing it for one poll must not end a sweep; the probe is still being
        asked.
        """
        try:
            payload = self._query("/api/v1/alerts", {})
        except (OSError, urllib.error.HTTPError, ValueError):
            return frozenset()
        firing = set()
        for alert in payload.get("data", {}).get("alerts", []):
            labels = alert.get("labels", {})
            name = str(labels.get("alertname", ""))
            if alert.get("state") != "firing" or not name.startswith(self.prefix):
                continue
            if labels.get("namespace") not in (None, self.namespace):
                continue
            if self.skip is not None and self.skip.fullmatch(name):
                continue
            entity = labels.get("deployment") or (workload_of(labels["pod"]) if labels.get("pod") else "")
            if entity:
                firing.add((name, str(entity)))
        return frozenset(firing)

    def traffic_rps(self, expression: str) -> float | None:
        """The storefront's request rate, or None when Prometheus could not answer."""
        try:
            results = self._query("/api/v1/query", {"query": expression})["data"]["result"]
        except (OSError, urllib.error.HTTPError, ValueError, KeyError):
            return None
        return float(results[0]["value"][1]) if results else 0.0


def _wait_healthy(
    namespace: str,
    timeout_s: float,
    held_at_zero: frozenset[str],
    probe: ProbeSpec | None,
    probe_url: str,
) -> tuple[bool, str]:
    """Poll until every deployment is ready and the probe is green again, or the deadline passes.

    A failed `kubectl` is treated as "not known yet" and polled again rather than as a broken site.
    Returning on the first error, which this did, ended a sweep on a transient API blip: the call
    failed once, the sweep declared the site unrecoverable and stopped, and the deployment it was
    waiting for turned out to be fine ninety seconds later. The API server is one more thing that
    can be briefly unavailable, and the deadline already bounds the wait.
    """
    deadline = time.monotonic() + timeout_s
    ready = total = 0
    verdict = "-"
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            ready, total = _deployments_ready(namespace, held_at_zero)
            last_error = None
            if total and ready == total:
                if probe is None:
                    return True, f"{ready}/{total}"
                verdict, _ = check(probe_url, probe)
                if verdict == "green":
                    return True, f"{ready}/{total}"
        except (subprocess.CalledProcessError, json.JSONDecodeError, KeyError) as error:
            last_error = error
        time.sleep(10)
    if last_error is not None:
        return False, f"cannot read deployments: {last_error}"
    return False, f"{ready}/{total} probe={verdict}"


def _stale_state() -> list[str]:
    return sorted(p.name for p in STATE_DIR.glob("*")) if STATE_DIR.exists() else []


def _load(library: Path) -> list[dict]:
    document = yaml.safe_load(library.read_text(encoding="utf-8"))
    return list(document["problems"] if isinstance(document, dict) else document)


def _round_robin(rows: list[dict]) -> list[dict]:
    """Interleave by family *and* by deployment, so consecutive cards share neither.

    Two things depend on this order. A sweep cut short by its budget must leave a thinner sample
    rather than a missing family, which taking one card of each family before the second of any
    gives. And consecutive cards must not sit on the same deployment: the previous card's alerts
    are still firing when the next one starts, and `Watch.alerts` only tells them apart by the
    deployment they name — a guard that does nothing when the predecessor is on that same
    deployment. Rotating each family's list by its own index is what breaks that alignment; the
    candidates come out of `scripts/gen_cards.py` family-major with identically ordered deployment
    lists, so without the rotation 58 of 98 consecutive Online Boutique pairs shared a target.
    """
    by_family: dict[str, list[dict]] = {}
    for row in rows:
        by_family.setdefault(str(row.get("family", "")), []).append(row)
    families = sorted(by_family)
    ordered: list[dict] = []
    for index in range(max((len(group) for group in by_family.values()), default=0)):
        for offset, family in enumerate(families):
            group = by_family[family]
            if index < len(group):
                ordered.append(group[(index + offset) % len(group)])
    return ordered


def _sweep_one(
    problem: dict,
    namespace: str,
    watch: Watch,
    probe_url: str,
    symptom_timeout_s: float,
) -> dict:
    """Inject one card, watch for its symptom, revert it, and report each step."""
    from faults.actuator import prepare

    record: dict[str, object] = {
        "problem_id": problem["problem_id"],
        "fault_key": problem["fault_key"],
        "family": problem.get("family"),
        "targets": list(problem.get("targets") or ()),
        "symptom": "none",
    }
    probe = probe_spec(problem["probe"])
    targets = frozenset(record["targets"])  # type: ignore[arg-type]
    before = watch.alerts()
    record["alerts_before"] = sorted(f"{rule}@{entity}" for rule, entity in before)
    # Each card has its own journey, and the health gate between cards only ever asked the previous
    # card's. A journey that is already red cannot be this card's symptom, so its verdict is read
    # and recorded before anything is injected.
    record["probe_before"], _ = check(probe_url, probe)

    try:
        prepared = prepare(
            problem["fault_key"],
            namespace=namespace,
            targets=tuple(problem.get("targets") or ()),
            category=problem.get("category", ""),
        )
    except Exception as error:  # noqa: BLE001 — the catalog raises its own type
        record["inject"] = "error"
        record["error"] = f"prepare: {error}"[:400]
        return record

    try:
        prepared.apply()
        record["inject"] = "ok"
    except Exception as error:  # noqa: BLE001 — every actuator raises its own type
        record["inject"] = "fail"
        record["error"] = str(error)[:400]
        return record

    start = time.monotonic()
    while time.monotonic() - start < symptom_timeout_s:
        verdict, evidence = check(probe_url, probe)
        if verdict == "red" and record["probe_before"] == "green":
            record.update(symptom="red", symptom_after_s=round(time.monotonic() - start, 1), evidence=evidence)
            break
        fired = {rule for rule, entity in watch.alerts() - before if entity in targets}
        if fired:
            record.update(symptom="alert", symptom_after_s=round(time.monotonic() - start, 1), alerts=sorted(fired))
            break
        time.sleep(POLL_S)

    try:
        prepared.revert()
        record["revert"] = "ok"
    except Exception as error:  # noqa: BLE001
        record["revert"] = "fail"
        record["error"] = str(error)[:400]
    return record


def _mark_schedulable(library: Path, admitted: set[str]) -> int:
    """Rewrite the admitted rows to ``schedulable: true``, leaving every other byte alone.

    Each library carries a header explaining what its pool measured, and rows an earlier
    hand-written pool contributed. Re-serialising the document would lose the first and reformat the
    second, so the edit is textual: inside each problem's block, the one ``schedulable`` line.
    """
    lines = library.read_text(encoding="utf-8").splitlines(keepends=True)
    current: str | None = None
    changed = 0
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("- problem_id:"):
            current = stripped.partition(":")[2].strip()
        elif stripped.startswith("schedulable:") and current in admitted and "false" in stripped:
            lines[index] = line.replace("false", "true")
            changed += 1
    library.write_text("".join(lines), encoding="utf-8")
    return changed


def _mark_refused(library: Path, refused: dict[str, str]) -> int:
    """Record a refused candidate's reason under its ``schedulable`` line, so no storm draws it again.

    `harness.schedule.candidate_filter` never draws a row that carries an ``unschedulable_reason``,
    which is what lets a schedule's admission loop reach a fixed point: a card the sweep
    refused cannot come back into the next regeneration. Textual for the same reason as
    `_mark_schedulable`, and a row that already carries a reason is left as it is.
    """
    lines = library.read_text(encoding="utf-8").splitlines(keepends=True)
    current: str | None = None
    reasoned: set[str] = set()
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("- problem_id:"):
            current = stripped.partition(":")[2].strip()
        elif stripped.startswith("unschedulable_reason:") and current is not None:
            reasoned.add(current)
    out: list[str] = []
    changed = 0
    for line in lines:
        out.append(line)
        stripped = line.strip()
        if stripped.startswith("- problem_id:"):
            current = stripped.partition(":")[2].strip()
        elif stripped.startswith("schedulable: false") and current in refused and current not in reasoned:
            indent = line[: len(line) - len(line.lstrip())]
            out.append(f"{indent}unschedulable_reason: {json.dumps(refused[current])}\n")
            changed += 1
    library.write_text("".join(out), encoding="utf-8")
    return changed


def refusal_reason(record: dict, ledger: Path) -> str:
    """Which of the four admission checks a swept card failed, and where the record is."""
    failed = [
        name
        for name, passed in (
            ("inject", record.get("inject") == "ok"),
            ("symptom", record.get("symptom") in ("red", "alert")),
            ("revert", record.get("revert") == "ok"),
            ("recovery", bool(record.get("green_after"))),
        )
        if not passed
    ]
    return f"failed admission ({', '.join(failed) or 'unrecorded'}), {ledger}"


def select_rows(
    rows: list[dict],
    *,
    wanted: set[str] | None,
    candidates: bool,
    only_candidates: bool,
    include_patch: bool,
    done: set[str],
) -> list[dict]:
    """The rows one sweep measures, family-interleaved.

    A row that carries an ``unschedulable_reason`` has been judged, by a sweep or by the library's
    author, and is never measured again; ``only_candidates`` leaves the admitted rows alone too,
    which is what a sweep of a freshly generated pool wants.
    """
    return _round_robin(
        [
            row
            for row in rows
            if (wanted is None or row["problem_id"] in wanted)
            and (candidates or wanted is not None or row.get("schedulable", True))
            and not (only_candidates and row.get("schedulable", True))
            and (include_patch or not str(row.get("fault_key", "")).startswith("patch."))
            and "unschedulable_reason" not in row
            and row["problem_id"] not in done
        ]
    )


def drawn_candidates(schedule: Path, library_rows: list[dict]) -> set[str]:
    """The rows ``schedule`` draws that no sweep has judged: ``schedulable: false`` and no reason."""
    config = yaml.safe_load(schedule.read_text(encoding="utf-8"))
    scheduled = {str(problem["problem_id"]) for problem in config.get("problems", [])}
    return {
        str(row["problem_id"])
        for row in library_rows
        if str(row["problem_id"]) in scheduled
        and not row.get("schedulable", True)
        and "unschedulable_reason" not in row
    }


def _mark_cards(cards_dir: Path, admitted: set[str]) -> int:
    """Flip the same verdict on each admitted card, so a card and its library row keep agreeing."""
    changed = 0
    for path in sorted(cards_dir.rglob("*.yaml")):
        if path.stem not in admitted:
            continue
        text = path.read_text(encoding="utf-8")
        if "schedulable: false" in text:
            path.write_text(text.replace("schedulable: false", "schedulable: true"), encoding="utf-8")
            changed += 1
    return changed


def _apply(args: argparse.Namespace) -> int:
    """Admit what an existing record already decided, without touching a cluster.

    A sweep is stopped by its budget, by an unhealthy site, or by hand; it writes its verdict for
    every card as it goes but rewrites the library only at the end. This banks the verdicts a
    stopped sweep already earned, so its cluster hours are not spent twice.
    """
    if not args.out.exists():
        print(f"no sweep record at {args.out}", flush=True)
        return 2
    records = [json.loads(line) for line in args.out.read_text(encoding="utf-8").splitlines() if line.strip()]
    admitted = {str(record["problem_id"]) for record in records if record.get("admitted")}
    print(f"{len(records)} cards swept, {len(admitted)} admitted", flush=True)
    print(f"marked {_mark_schedulable(args.library, admitted)} rows schedulable in {args.library}", flush=True)
    if args.cards_dir:
        print(f"marked {_mark_cards(args.cards_dir, admitted)} cards schedulable in {args.cards_dir}", flush=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--namespace", default="astronomy-shop-a")
    parser.add_argument("--library", type=Path, default=LIBRARY)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--resume", action="store_true", help="skip cards already recorded in --out")
    parser.add_argument("--candidates", action="store_true", help="sweep schedulable: false rows too")
    parser.add_argument("--only-candidates", action="store_true", help="sweep schedulable: false rows only")
    parser.add_argument(
        "--admit",
        action="store_true",
        help="rewrite admitted rows to schedulable: true, and give each refused candidate its reason",
    )
    parser.add_argument("--cards-dir", type=Path, help="the card tree to keep in step with --admit")
    parser.add_argument(
        "--apply-admissions",
        action="store_true",
        help="admit from an existing --out and touch no cluster; how a sweep stopped early is banked",
    )
    parser.add_argument("--probe-url", default="http://127.0.0.1:8080")
    parser.add_argument("--prometheus-url", default="http://127.0.0.1:9090")
    parser.add_argument("--alert-prefix", default="", help="the application's pack alert prefix, e.g. OB")
    parser.add_argument("--skip-alerts", default="", help="regex of alert names that never clear on this host")
    parser.add_argument("--traffic-query", default="", help="PromQL for the storefront's request rate")
    parser.add_argument("--symptom-timeout-s", type=float, default=300.0, help="how long a symptom may take to appear")
    parser.add_argument("--health-timeout-s", type=float, default=420.0)
    parser.add_argument("--budget-s", type=float, default=0.0, help="stop after this much wall clock (0 = no cap)")
    parser.add_argument("--include-patch", action="store_true", help="include patch.* cards (needs image builds)")
    parser.add_argument("--stop-after-unhealthy", type=int, default=1)
    parser.add_argument(
        "--from-schedule",
        type=Path,
        help="sweep only the unswept candidates this storm config draws",
    )
    args = parser.parse_args()

    if args.apply_admissions:
        if args.library == LIBRARY:
            print("--apply-admissions needs the --library the record was swept against", flush=True)
            return 2
        return _apply(args)

    done: set[str] = set()
    if args.resume and args.out.exists():
        done = {json.loads(line)["problem_id"] for line in args.out.read_text().splitlines() if line.strip()}

    library_rows = _load(args.library)
    wanted = drawn_candidates(args.from_schedule, library_rows) if args.from_schedule else None
    rows = select_rows(
        library_rows,
        wanted=wanted,
        candidates=args.candidates or args.only_candidates,
        only_candidates=args.only_candidates,
        include_patch=args.include_patch,
        done=done,
    )
    print(f"{len(rows)} cards to sweep ({len(done)} already done), namespace {args.namespace}", flush=True)

    watch = Watch(args.prometheus_url, args.namespace, args.alert_prefix, args.skip_alerts)
    try:
        held_at_zero = _held_at_zero(args.namespace)
    except (subprocess.CalledProcessError, json.JSONDecodeError, KeyError) as error:
        print(f"refusing to start: cannot read {args.namespace} deployments: {error}", flush=True)
        return 2
    if held_at_zero:
        print(f"exempt from the health gate, held at zero by the site: {sorted(held_at_zero)}", flush=True)

    if args.traffic_query:
        rps = watch.traffic_rps(args.traffic_query)
        if rps is None or rps < MIN_TRAFFIC_RPS:
            print(f"refusing to start: storefront traffic is {rps} rps, below {MIN_TRAFFIC_RPS}", flush=True)
            return 2
        print(f"storefront traffic {rps:.2f} rps", flush=True)

    healthy, detail = _wait_healthy(args.namespace, args.health_timeout_s, held_at_zero, None, args.probe_url)
    if not healthy:
        print(f"refusing to start: {args.namespace} is {detail}", flush=True)
        return 2

    args.out.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + args.budget_s if args.budget_s else None
    admitted: set[str] = set()
    refused: dict[str, str] = {}
    unhealthy = swept = 0
    finished = True
    with args.out.open("a", encoding="utf-8") as sink:
        for index, problem in enumerate(rows, start=1):
            if deadline is not None and time.monotonic() > deadline:
                print(f"budget spent after {swept} cards; {len(rows) - swept} left unmeasured", flush=True)
                finished = False
                break
            record = _sweep_one(problem, args.namespace, watch, args.probe_url, args.symptom_timeout_s)
            time.sleep(SETTLE_S)
            healthy, detail = _wait_healthy(
                args.namespace, args.health_timeout_s, held_at_zero, probe_spec(problem["probe"]), args.probe_url
            )
            record["green_after"] = healthy
            record["ready"] = detail
            record["stale_state"] = _stale_state()
            record["admitted"] = (
                record.get("inject") == "ok"
                and record["symptom"] in ("red", "alert")
                and record.get("revert") == "ok"
                and healthy
            )
            if record["admitted"]:
                admitted.add(str(record["problem_id"]))
            else:
                # Every sweep's refusal stands; `_mark_refused` writes it only onto a
                # row that is still a candidate, so a re-swept admitted row is never demoted here.
                refused[str(record["problem_id"])] = refusal_reason(record, args.out)
            sink.write(json.dumps(record, sort_keys=True) + "\n")
            sink.flush()
            swept += 1
            print(
                f"[{index:3d}/{len(rows)}] {problem['problem_id'][:56]:56} "
                f"inj={record.get('inject', '-'):5} sym={record['symptom']:5} rev={record.get('revert', '-'):5} "
                f"{'ADMIT' if record['admitted'] else '     '} {detail}",
                flush=True,
            )
            if not healthy:
                unhealthy += 1
                if unhealthy >= args.stop_after_unhealthy:
                    print(
                        f"stopping: {args.namespace} did not recover after "
                        f"{problem['problem_id']}; the rest would sweep a broken site",
                        flush=True,
                    )
                    finished = False
                    break

    print(f"swept {swept}, admitted {len(admitted)}", flush=True)
    if args.admit and admitted:
        print(f"marked {_mark_schedulable(args.library, admitted)} rows schedulable in {args.library}", flush=True)
        if args.cards_dir:
            print(f"marked {_mark_cards(args.cards_dir, admitted)} cards schedulable in {args.cards_dir}", flush=True)
    if args.admit and refused:
        print(f"recorded {_mark_refused(args.library, refused)} refusals in {args.library}", flush=True)
    # A caller must be able to tell a finished sweep from one the budget or a broken site cut short.
    return 0 if finished else 1


if __name__ == "__main__":
    sys.exit(main())
