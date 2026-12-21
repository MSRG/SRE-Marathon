"""What an alert is about, and when an occurrence was open — the two facts attribution needs."""

from collections.abc import Mapping

from scoring.records import Alert, Event

DEPLOYMENT_LABEL = "deployment"
"""The label that names a workload outright. The kube-state rules carry it."""

POD_LABEL = "pod"
"""The label the six kube-state pod rules carry. A pod name is a workload name plus what
Kubernetes appends to it, so it names the workload once that is taken back off."""

SERVICE_LABELS = ("service_name", "service")
"""The labels that name a workload directly. OpenTelemetry says ``service_name``; some rules say
``service``. Read before a route path, which only names a workload through ``routes.json``."""

ROUTE_LABELS = ("target", "http_route")
"""The labels that hold a request path such as ``/api/products``. A path names a route, not a
workload, so it only resolves to an entity through a release's ``routes.json``."""

NAMESPACE_LABELS = ("namespace", "k8s_namespace_name")
"""The two spellings of one fact. kube-state-metrics says ``namespace``; the OpenTelemetry
Collector says ``k8s_namespace_name``."""

REVERT_GRACE_S = 60.0
"""How long past a revert an alert still belongs to the occurrence it was lifted from.

An alert is a lagging indicator: a rule with a two-minute range and a ``for:`` clause keeps firing
after the fault is gone. Charging that alert to nothing would push it into correlation's noise
set. Sixty seconds is one scrape interval past the longest ``for:`` in the frozen pack.
"""

POD_SUFFIX_LENGTH = 5
"""The random suffix Kubernetes gives a ReplicaSet's pod, in characters."""

REPLICASET_HASH_LENGTHS = range(5, 11)
"""The lengths a ReplicaSet's pod-template hash takes."""

HASH_ALPHABET = frozenset("bcdfghjklmnpqrstvwxz2456789")
"""The alphabet Kubernetes builds those two suffixes from (``apimachinery``'s ``rand.String``).

It has no vowels and no ``0`` or ``1``, which is what makes a suffix tellable from a real name
segment. Without it, ``otel-collector-x7k2p`` — a DaemonSet pod, with one suffix — would read as a
workload called ``otel``, because ``collector`` is nine lowercase alphanumerics and would pass for a
pod-template hash.
"""


def workload_of(pod_name: str) -> str:
    """The workload a pod belongs to, or the name unchanged when it is not a pod's.

    A Deployment's pod is ``<workload>-<replicaset hash>-<pod suffix>`` and a StatefulSet's is
    ``<workload>-<ordinal>``. Those are the two shapes Kubernetes builds, and taking either apart is
    unambiguous. A DaemonSet's or a Job's pod carries one suffix that is indistinguishable from a
    real name segment, so it is left alone rather than guessed at: the result then matches no cone
    and the alert lands on the noise side, which is the honest answer.
    """
    parts = pod_name.split("-")
    if len(parts) >= 2 and parts[-1].isdigit():
        return "-".join(parts[:-1])
    if len(parts) >= 3 and _is_pod_suffix(parts[-1]) and _is_replicaset_hash(parts[-2]):
        return "-".join(parts[:-2])
    return pod_name


def entity_of(alert: Alert, routes: Mapping[str, str]) -> str | None:
    """The workload this alert is about, or None when no label names one.

    None is an honest and common answer: ``HighRequestErrorRate`` groups by namespace alone, so
    nothing in it names a service. Attribution treats such an alert as a candidate for every
    occurrence open in its namespace rather than inventing a target for it.
    """
    deployment = alert.labels.get(DEPLOYMENT_LABEL)
    if deployment:
        return deployment
    pod = alert.labels.get(POD_LABEL)
    if pod:
        return workload_of(pod)
    for label in SERVICE_LABELS:
        service = alert.labels.get(label)
        if service:
            return service
    for label in ROUTE_LABELS:
        route = alert.labels.get(label)
        if route and route in routes:
            return routes[route]
    return None


def namespace_of(alert: Alert) -> str:
    """The namespace this alert came from, or empty when it carries neither spelling of one."""
    for label in NAMESPACE_LABELS:
        value = alert.labels.get(label)
        if value:
            return value
    return ""


def namespaces_agree(left: str, right: str) -> bool:
    """Whether two namespaces may name the same zone.

    An empty one is silence, not a zone: a bundle recorded before the ledger namespace field existed
    and a rule that carries no namespace label produces no alert namespace. The scorer cannot refute
    the match in either case and must not invent a refutation.
    """
    return not left or not right or left == right


def revert_times(events: tuple[Event, ...]) -> dict[tuple[str, int], float]:
    """When each occurrence was lifted, from the first ``revert`` event naming it.

    An occurrence with no such event was never lifted, so it stays open to the end of the run — which
    is every occurrence in every bundle recorded before the event existed.
    """
    lifted: dict[tuple[str, int], float] = {}
    for event in events:
        if event.kind != "revert":
            continue
        key = _occurrence_key(event.target)
        if key is not None and key not in lifted:
            lifted[key] = event.ts_s
    return lifted


def _occurrence_key(target: str) -> tuple[str, int] | None:
    problem_id, _, index = target.rpartition("/")
    if not problem_id or not index.isdigit():
        return None
    return problem_id, int(index)


def _is_pod_suffix(part: str) -> bool:
    return len(part) == POD_SUFFIX_LENGTH and _is_hash(part)


def _is_replicaset_hash(part: str) -> bool:
    return len(part) in REPLICASET_HASH_LENGTHS and _is_hash(part)


def _is_hash(part: str) -> bool:
    return set(part) <= HASH_ALPHABET
