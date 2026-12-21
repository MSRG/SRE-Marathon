"""Controlled return of one failed-over site domain to its owner zone."""

import argparse
import shlex
import time
from collections.abc import Callable

from deploy import DR_CONSUMERS, reconcile_postgres_owner, wait_for_app_rollout
from site_profile import Site, load_inventory
from sregym.service.kubectl import KubeCtl

# Run with cwd set to this directory, so the repo root is not on sys.path. These strings are the
# subset of faults.kube_conflict.TRANSIENT_SIGNS a scale can produce. The failback retry test pins
# the two sets together.
SCALE_RETRY_SIGNS = (
    "etcdserver: request timed out",
    "etcdserver: leader changed",
    "connection reset by peer",
    "connection refused",
    "connect: no route to host",
    "was refused - did you specify the right host or port",
    "server sent goaway",
    "i/o timeout",
    ": eof",
    "unexpected eof",
)
SCALE_ATTEMPTS = 4
SCALE_BACKOFF_S = 3.0


def retry_scale(operation: Callable[[], str], *, describe: str) -> str:
    """Re-send a declarative scale that never reached the API server.

    Only the losses above are retried; a refusal is a verdict and must surface at once. Giving up
    part way through leaves the site in the one state nothing else recovers from — some deployments
    back at one replica and the rest at zero, with the fault already reverted and no fence left for
    the controller to clear.
    """
    last: Exception | None = None
    for attempt in range(1, SCALE_ATTEMPTS + 1):
        try:
            return operation()
        except Exception as error:  # noqa: BLE001 — exec_command_checked raises bare RuntimeError
            if not any(sign in str(error).lower() for sign in SCALE_RETRY_SIGNS):
                raise
            last = error
            print(f"{describe}: never reached the API server (attempt {attempt} of {SCALE_ATTEMPTS})", flush=True)
            if attempt < SCALE_ATTEMPTS:
                time.sleep(SCALE_BACKOFF_S)
    raise RuntimeError(f"{describe}: still failing after {SCALE_ATTEMPTS} attempts: {last}") from last


def valkey_master(kubectl: KubeCtl, site: Site) -> str:
    return kubectl.exec_command_checked(
        f"kubectl exec deployment/valkey-sentinel-witness --namespace {shlex.quote(site.state_namespace)} "
        f"--container sentinel -- valkey-cli -p 26379 --raw SENTINEL get-master-addr-by-name {shlex.quote(site.id)}"
    ).splitlines()[0]


def valkey_role(kubectl: KubeCtl, site: Site, member: str) -> str:
    return kubectl.exec_command_checked(
        f"kubectl exec pod/valkey-{member}-0 --namespace {shlex.quote(site.state_namespace)} "
        f"--container valkey -- valkey-cli --raw ROLE"
    ).splitlines()[0]


def failback_valkey(kubectl: KubeCtl, site: Site) -> None:
    owner = f"valkey-owner-0.valkey-owner.{site.state_namespace}.svc.cluster.local"
    owner_ip = kubectl.exec_command_checked(
        f"kubectl get pod/valkey-owner-0 --namespace {shlex.quote(site.state_namespace)} "
        "--output jsonpath='{.status.podIP}'"
    ).strip()
    owner_addresses = {owner, owner_ip}
    if (
        valkey_master(kubectl, site) in owner_addresses
        and valkey_role(kubectl, site, "owner") == "master"
        and valkey_role(kubectl, site, "dr") == "slave"
    ):
        return
    namespace = shlex.quote(site.state_namespace)
    sentinel_targets = (
        "deployment/valkey-sentinel-witness",
        "pod/valkey-owner-0",
        "pod/valkey-dr-0",
    )
    for target in sentinel_targets:
        kubectl.exec_command_checked(
            f"kubectl exec {target} --namespace {namespace} --container sentinel -- "
            f"valkey-cli -p 26379 SENTINEL REMOVE {shlex.quote(site.id)}"
        )
    kubectl.exec_command_checked(
        f"kubectl exec pod/valkey-owner-0 --namespace {namespace} --container valkey -- valkey-cli REPLICAOF NO ONE"
    )
    kubectl.exec_command_checked(
        f"kubectl exec pod/valkey-dr-0 --namespace {namespace} --container valkey -- "
        f"valkey-cli REPLICAOF {shlex.quote(owner)} 6379"
    )
    for target in sentinel_targets:
        prefix = f"kubectl exec {target} --namespace {namespace} --container sentinel -- valkey-cli -p 26379 SENTINEL"
        kubectl.exec_command_checked(f"{prefix} MONITOR {shlex.quote(site.id)} {shlex.quote(owner)} 6379 2")
        kubectl.exec_command_checked(
            f"{prefix} SET {shlex.quote(site.id)} down-after-milliseconds 5000 failover-timeout 15000 parallel-syncs 1"
        )
    for _ in range(30):
        if (
            valkey_master(kubectl, site) in owner_addresses
            and valkey_role(kubectl, site, "owner") == "master"
            and valkey_role(kubectl, site, "dr") == "slave"
        ):
            return
        time.sleep(2)
    raise RuntimeError(f"{site.id} Valkey did not fail back to owner")


def prefer_owner_kafka_leaders(kubectl: KubeCtl, site: Site) -> None:
    namespace = shlex.quote(site.state_namespace)
    pod = kubectl.exec_command_checked(
        f"kubectl get pod --namespace {namespace} --selector strimzi.io/pool-name=broker-owner "
        "--output jsonpath='{.items[0].metadata.name}'"
    ).strip()
    if not pod:
        raise RuntimeError(f"{site.id} owner Kafka broker is unavailable")
    kubectl.exec_command_checked(
        f"kubectl exec pod/{shlex.quote(pod)} --namespace {namespace} -- "
        "/opt/kafka/bin/kafka-leader-election.sh "
        "--bootstrap-server kafka-kafka-bootstrap:9092 --election-type preferred --all-topic-partitions"
    )


def restore_app_ownership(kubectl: KubeCtl, site: Site) -> None:
    """Stand the owner stack back up and put the DR consumers away.

    Both scales are retried on a lost request: an etcd timeout can fail `kubectl scale deployment --all`
    part-way, leaving the site half up with nothing else to finish the job. Both commands are
    declarative and idempotent, so re-sending one costs nothing.
    """
    dr = shlex.quote(site.dr_namespace)
    active = shlex.quote(site.active_namespace)
    retry_scale(
        lambda: kubectl.exec_command_checked(
            f"kubectl scale deployment {' '.join(DR_CONSUMERS)} --namespace {dr} --replicas=0"
        ),
        describe=f"scaling the {site.id} DR consumers down",
    )
    retry_scale(
        lambda: kubectl.exec_command_checked(f"kubectl scale deployment --all --namespace {active} --replicas=1"),
        describe=f"scaling the {site.id} owner stack up",
    )
    wait_for_app_rollout(kubectl, site.active_namespace)


def failback_site(site: Site) -> None:
    """Restore state leadership and foreground processing to the owner site."""
    kubectl = KubeCtl()
    reconcile_postgres_owner(kubectl, site)
    failback_valkey(kubectl, site)
    prefer_owner_kafka_leaders(kubectl, site)
    restore_app_ownership(kubectl, site)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", choices=[site.id for site in load_inventory().sites])
    args = parser.parse_args()
    site = next(site for site in load_inventory().sites if site.id == args.site)
    failback_site(site)


if __name__ == "__main__":
    main()
