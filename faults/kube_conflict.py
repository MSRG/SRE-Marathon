"""Retrying a Kubernetes write that lost the optimistic-concurrency race.

`kubectl replace` sends a `resourceVersion` and the API server refuses the write if the object has
moved since. Every actuator here reads the current version first, so each one looks safe on its own.
None of them is: the object being written is a Deployment the fault is mutating or restoring, so
Kubernetes is actively reconciling it and bumps the version on its own, inside whatever window
separates the read from the write.

Injecting and reverting all 116 schedulable cards against a live cluster, 14 reverts lose this race,
and the inject path loses it as often. The cost is not the lost write: a revert that raises never
releases its lock, and the injector refuses every later fault on a locked deployment.

The fix is a read-modify-write loop, which is what the API's optimistic concurrency asks for: on a
conflict or a dropped request, read the new version and build it again. It lives here rather than in one
actuator because `service_actuators` and `complex_actuators` both write deployments the same way and
both lost the same race.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable

logger = logging.getLogger("mirage.faults.kube")

ATTEMPTS = int(os.environ.get("MARATHON_KUBE_WRITE_ATTEMPTS", "10"))
"""How many times a write is rebuilt and retried before the object is called un-writable.

Ten because a rollout the injection itself started takes seconds to settle, and giving up early is
the expensive direction: a revert that gives up leaves a lock that costs every later fault on that
deployment. Six was tried first and was still short for `frontend` and `recommendation`, the two
deployments the card pool targets most."""

BACKOFF_S = float(os.environ.get("MARATHON_KUBE_WRITE_BACKOFF_S", "1.5"))


CONFLICT_SIGNS = ("error from server (conflict)", "the object has been modified")
"""The two wordings of the same refusal: the object moved between the read and the write.

The first is how kubectl renders a `Conflict` status, the second is the sentence the API server
puts in the message body. `cluster_actuators` carried its own retry loop matching only the second,
and folding that loop into this one must not narrow what it catches.

Both key on the server's verdict rather than on the bare word `conflict`, which also matched text
the server merely quotes back. `exec_command_checked` raises
`Command failed (exit N): {command}: {stderr}`, so the haystack holds our own command line and
every name the message quotes, and `sidecar-port-conflict` injects a container called
`marathon-port-conflict`. Its duplicate-container rejection,
`spec.template.spec.containers[2].name: Duplicate value: "marathon-port-conflict"`, would otherwise
be read as a lost race and retried until "still being reconciled" replaced the real error.

Scoped to `kubectl replace`/`create -f -`, the only writes this module retries. Server-side apply
renders a conflict differently (`Apply failed with 1 conflict: conflict with "helm": .spec.replicas`)
and would need its own sign if a write path ever used it; `grep -r server-side faults/` is empty
today."""


def is_conflict(error: Exception) -> bool:
    """Whether the API server refused a write because the object moved, rather than on its merits."""
    text = str(error).lower()
    return any(sign in text for sign in CONFLICT_SIGNS)


TRANSIENT_SIGNS = (
    "connection reset by peer",
    "connection refused",
    "connect: no route to host",
    "was refused - did you specify the right host or port",
    "server sent goaway",
    "i/o timeout",
    ": eof",
    "unexpected eof",
    "please wait before attempting to trigger another",
    "etcdserver: request timed out",
    "etcdserver: leader changed",
)
"""Failures where the request never got an answer, rather than got a refusal.

The two etcd lines are the API server answering that its own store did not: on a kind host under
disk pressure a `kubectl replace` of a one-replica deployment came back `etcdserver: request timed
out` with the write already landed, so giving up on it would leave the object half-restored.

The first six are the API server going briefly unreachable — this cluster reaches it through a
keepalived VIP, and a reset there is indistinguishable at the client from a refusal. A revert that
gives up on one leaves its deployment mutated and the sweep stopped.

`no route to host` is matched with the `connect: ` that precedes it, for the same reason `eof` is
matched with its separator. Go renders the syscall as `dial tcp <ip>:<port>: connect: no route to
host`, so the prefix is in every real one, while a message that merely quotes a value containing the
words cannot match. It is a distinct errno from the refusal above it — EHOSTUNREACH means no route
existed, ECONNREFUSED means something answered with a reset — and it is what a VIP that stops
routing without failing over produces.

The next two come from the API server restarting, as in a VIP failover. `connection refused` above
is the Go dialer's wording; kubectl composes its own top-level message, `The connection to the server
<host> was refused - did you specify the right host or port?`, which that sign does not match. The sign
names the failure clause rather than the opening `the connection to the server`, which also prefixes
kubectl messages that are not refusals at all.

It does not separate a refused API server from a misconfigured kubeconfig: kubectl writes the same
sentence for both, so a clone pointed at `localhost:8080` retries four times before reporting. That
is the deliberate trade — nine seconds spent on a misconfiguration that was going to fail anyway,
against a real refusal costing a card.

`connection refused` above is deliberately left unanchored, though a quoted value can trip it. The
Go dialer does render it as `connect: connection refused`, but a client raising a bare `Connection
refused` is far more likely than a Kubernetes object named after the phrase, and this predicate
exists to stop a missed connection failure costing a run. `server sent goaway` is the same restart
seen one layer down: `http2: server sent GOAWAY and closed the connection; LastStreamID=1,
ErrCode=NO_ERROR` is a graceful close, and the stream id says the request after it was never
processed at all — which makes it a safer retry than the reset already listed.

`eof` is matched with the `": "` that precedes it, because three letters on their own also match a
name or value the message quotes back, the way the bare word `conflict` did above. Go puts EOF at
the end of a wrapped error chain and `exec_command_checked` composes
`Command failed (exit N): {command}: {stderr}`, so a real one always follows that separator. It also
puts `unexpected eof` back to work, which the shorter substring had subsumed.

The last is `kubectl rollout restart` refusing a second restart inside one second. It is a rate
limit, not a verdict on the request, and waiting is the whole remedy.
"""


def is_transient(error: Exception) -> bool:
    """Whether the write failed without the API server ever ruling on it."""
    text = str(error).lower()
    return any(sign in text for sign in TRANSIENT_SIGNS)


def retry_write[T](operation: Callable[[], T], *, describe: str, attempts: int = ATTEMPTS) -> T:
    """Run one read-modify-write, rebuilding it whenever the write did not stick.

    Two failures are retried and they are not the same thing. A **conflict** means the API server
    read the request and refused it because the object moved. A **transient** failure means the
    request never got an answer at all — a reset on the way to the API server, or a rate limit on
    `kubectl rollout restart`. Both are safe to rebuild from a fresh read, and neither is a verdict
    on whether the change is valid.

    `operation` must do the *whole* thing — read the object, apply its change, write it — because a
    retry that re-sent the body which already lost would lose again with certainty. Anything it
    raises that is not a conflict propagates at once: a change that cannot be applied to the current
    state is not a race, and retrying it only delays the real error and hides it.
    """
    last: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return operation()
        except Exception as error:  # noqa: BLE001 — each kubectl wrapper raises its own type
            if is_conflict(error):
                reason = "lost a version race"
            elif is_transient(error):
                reason = "never reached the API server"
            else:
                raise
            last = error
            logger.warning("%s %s (attempt %d of %d); re-reading", describe, reason, attempt, attempts)
            time.sleep(BACKOFF_S)
    raise RuntimeError(f"{describe}: still being reconciled after {attempts} attempts: {last}") from last


def _stored_as_sent(stored: object, sent: object) -> bool:
    """Whether `stored` is what a write of `sent` leaves behind: every value sent, plus defaulting.

    Equality is the wrong question for "did my write land". The API server defaults every
    sub-object a mutation adds, and all of it lands inside `spec`: a new container comes back
    carrying `imagePullPolicy`, `terminationMessagePath`, `terminationMessagePolicy` and
    `resources`, a new probe carrying `timeoutSeconds`, `successThreshold` and `periodSeconds`.
    Defaulting only ever adds keys, so containment is exactly the trace a landed write leaves —
    and a read taken before the write still fails it, because the mutation itself is missing.

    Three other predicates were tried and rejected. Comparing the fresh read against the previous
    read is immune to defaulting but answers a weaker question: any spec movement by anyone reads
    as "my write landed", which skips an injection whose write was genuinely lost and reports it as
    applied — silent ground-truth poisoning. Asking the mutate closure whether its own change is
    already present makes every family state its precondition twice, once as a mutation and once as
    a predicate, with nothing keeping the two in step. `metadata.generation` is wrong in the same
    silent direction as the previous-read comparison: the Deployment strategy bumps it on an
    annotation change alone, and a rollout left running by the previous revert bumps it with no
    write of ours landing. Containment's own failure mode is loud instead: if the server ever
    rewrote a value we sent, containment fails, the retry re-runs `mutate`, and the actuator raises
    and rolls back — today's behaviour, visible, never a silently-uninjected fault.
    """
    if isinstance(sent, dict):
        return isinstance(stored, dict) and all(
            key in stored and _stored_as_sent(stored[key], value) for key, value in sent.items()
        )
    if isinstance(sent, list):
        return (
            isinstance(stored, list)
            and len(stored) == len(sent)
            and all(_stored_as_sent(item, value) for item, value in zip(stored, sent, strict=True))
        )
    return stored == sent


def _written_body(resource: dict[str, object]) -> dict[str, object]:
    """The half of a resource a fault writes, with what the API server owns cut.

    Strips `metadata`, whose `resourceVersion` always differs between two reads of the same object,
    and `status`, which only the controller writes. What is left is whatever the object actually is
    to a fault: `spec` for a Deployment or Service, `data` for a ConfigMap, alongside `kind` and
    `apiVersion`, which never move and so never defeat the comparison.
    """
    return {key: value for key, value in resource.items() if key not in ("metadata", "status")}


def retry_mutating_write(
    read: Callable[[], dict[str, object]],
    build: Callable[[dict[str, object]], dict[str, object]],
    send: Callable[[dict[str, object]], None],
    *,
    describe: str,
) -> None:
    """Run a read-modify-write whose `build` refuses an object that already carries its own change.

    A retry can follow a write that *landed* and whose acknowledgment was lost to one of
    `TRANSIENT_SIGNS` — the keepalived-VIP reset this cluster reaches its API server through. The
    fresh read then already carries the change, and a `build` that refuses an object which already
    has it (`"deployment already defines GOGC"`, `"already has hang-init"`) raises something that is
    neither a conflict nor transient, so it propagates and the caller rolls back a fault that is live
    on the cluster. `retry_write` alone cannot tell this case from a genuine rebuild, because it
    never sees what was sent last time.

    `_stored_as_sent` is the guard rather than plain equality, because the API server defaults every
    sub-object a mutation adds and the sent body never carries those defaults. Compared over
    `_written_body` rather than only `spec`, so the same guard covers a ConfigMap's `data` alongside
    a Deployment's or a Service's `spec` — one caller writing more than one kind of object still gets
    one guard.
    """
    sent: dict[str, object] | None = None

    def apply_once() -> None:
        nonlocal sent
        current = read()
        if sent is not None and _stored_as_sent(_written_body(current), _written_body(sent)):
            return
        body = build(current)
        sent = body
        send(body)

    retry_write(apply_once, describe=describe)
