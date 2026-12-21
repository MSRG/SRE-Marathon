"""Symmetric Kubernetes actuators for service-generic faults, on any application the inventory names."""

from __future__ import annotations

import copy
import json
import logging
import os
import shlex
import time
from functools import cached_property
from pathlib import Path

import yaml
from sregym.service.kubectl import KubeCtl

from faults.app_inventory import ASTRONOMY, AppInventory, inventory
from faults.cluster_actuators import BAD_PORT_RANGE, SYSCTL_NAME
from faults.kube_conflict import retry_mutating_write, retry_write

logger = logging.getLogger("mirage.faults.service_actuators")


PEER_ZONE = {"z-a": "z-b", "z-b": "z-a"}
ZONE_LABEL = "topology.kubernetes.io/zone"
HOSTNAME_LABEL = "kubernetes.io/hostname"
IN_PLACE_ROLLING_UPDATE = {
    "type": "RollingUpdate",
    "rollingUpdate": {"maxUnavailable": 1, "maxSurge": 0},
}
UNSCHEDULABLE_MEMORY_REQUEST = "512Gi"
TOO_SMALL_MEMORY_LIMIT = "10Mi"
WRONG_SERVICE_TARGET_PORT = 9999
VALKEY_GATEWAY = "valkey-gateway"
VALKEY_GATEWAY_CONFIG_KEY = "haproxy.cfg"
MISSING_TOLERATION_TAINT = {"key": "marathon.io/fault", "value": "blocked", "effect": "NoSchedule"}
TAINT_SPEC = "marathon.io/fault=blocked:NoSchedule"
ROUTE_LABEL_KEY = "marathon.io/service-route"
ROUTE_LABEL_VALUE = "recommendation"
PSA_ENFORCE_LABEL = "pod-security.kubernetes.io/enforce"
PSA_ENFORCE_VERSION_LABEL = "pod-security.kubernetes.io/enforce-version"
CLUSTER_DNS_TEMPLATE = "template ANY ANY svc.cluster.local"
CLUSTER_DNS_BLOCK = (
    f'    {CLUSTER_DNS_TEMPLATE} {{\n        match ".*\\.svc\\.cluster\\.local\\.?$"\n        rcode NXDOMAIN\n    }}\n'
)
DUMMY_TOLERATION = {"key": "dummy-key", "operator": "Exists", "effect": "NoSchedule"}
VALKEY_DR = "valkey-dr"
VALKEY_DR_PVC = "data-valkey-dr-0"
RWO_PVC_NAME = "marathon-rwo-frontend"
RWO_VOLUME_NAME = "marathon-rwo"
RWO_PVC_FAULT_LABEL = {"mirage.io/managed-fault": "rwo-pvc-replica-conflict"}
RWO_PVC_OWNER_LABEL = "mirage.io/frontend-uid"
RWO_PVC_SPEC = {
    "accessModes": ["ReadWriteOnce"],
    "resources": {"requests": {"storage": "1Gi"}},
    "storageClassName": "standard",
    "volumeMode": "Filesystem",
}
STATE_DIR = Path(os.environ.get("MARATHON_FAULT_STATE_DIR", "/tmp/sre-marathon/fault-state"))
DNS_LOCK = "cluster-service-dns.lock"
# Must match envs/apps/astronomy-shop/site_profile.py; its hyphenated package path is not importable.
KUBECTL_IMAGE = "registry.k8s.io/kubectl@sha256:d08f476d04d0e30f426f06bc6ff6c38913aaa4591943046b77e2f74a72d3611c"
RBAC_FAMILY = "init-container-rbac-denial"
RBAC_INIT_CONTAINER = "config-loader"
NETEM_TAG = "mirage/netem:alpine3.20-iproute2"
"""Alpine 3.20 with iproute2. Build and load it as the README describes."""


def netem_image() -> str:
    """The netem sidecar image.

    On kind the image is side-loaded, so the tag stays bare. When `MIRAGE_REGISTRY` is set, prefix
    the tag so the nodes can pull it. `MIRAGE_NETEM_IMAGE` overrides both. Resolved per call.
    """
    registry = os.environ.get("MIRAGE_REGISTRY", "").rstrip("/")
    return os.environ.get("MIRAGE_NETEM_IMAGE") or (f"{registry}/{NETEM_TAG}" if registry else NETEM_TAG)


NETEM_CONTAINER = "netem"
NETEM_VARIANTS = {"slow-dependency": "delay 2000ms", "lossy-dependency": "loss 40%"}
"""What each dependency family hands `tc netem` for the pod's interface."""
NETEM_START_TIMEOUT_S = 300.0
"""How long an injection waits for its sidecar to run before it rolls back and fails."""
NETEM_POLL_S = 5.0
IMAGE_PULL_FAILURES = frozenset({"ErrImagePull", "ImagePullBackOff", "ErrImageNeverPull", "InvalidImageName"})


class ServiceActuatorError(RuntimeError):
    """A service actuator could not preserve or restore its exact prior state."""


def _validate(app: AppInventory, targets: list[str]) -> str:
    if len(targets) != 1 or targets[0] not in app.services:
        raise ValueError(f"expected one eligible {app.app} service, got {targets!r}")
    return targets[0]


def _validate_target(app: AppInventory, targets: list[str], expected: str) -> str:
    service = _validate(app, targets)
    if service != expected:
        raise ValueError(f"expected target {expected!r}, got {service!r}")
    return service


def _require_astronomy(app: AppInventory) -> None:
    """The gateway, DR and two-service families act on Astronomy Shop objects only."""
    if app.app != ASTRONOMY:
        raise ValueError(f"an Astronomy Shop fault; unsupported for {app.app!r}")


def _validate_gateway(app: AppInventory, targets: list[str]) -> str:
    _require_astronomy(app)
    if targets != [VALKEY_GATEWAY]:
        raise ValueError(f"expected target {VALKEY_GATEWAY!r}, got {targets!r}")
    return VALKEY_GATEWAY


def _validate_valkey_dr(app: AppInventory, targets: list[str]) -> str:
    _require_astronomy(app)
    if targets != [VALKEY_DR]:
        raise ValueError(f"expected target {VALKEY_DR!r}, got {targets!r}")
    return VALKEY_DR


def _validate_wrong_pods(app: AppInventory, targets: list[str]) -> tuple[str, str]:
    _require_astronomy(app)
    if targets != ["recommendation", "quote"]:
        raise ValueError(f"expected target ['recommendation', 'quote'], got {targets!r}")
    return "recommendation", "quote"


def _clean_resource(resource: dict[str, object]) -> dict[str, object]:
    clean = copy.deepcopy(resource)
    clean.pop("status", None)
    metadata = clean.get("metadata")
    if isinstance(metadata, dict):
        for field in ("creationTimestamp", "generation", "managedFields", "resourceVersion", "uid"):
            metadata.pop(field, None)
    return clean


def _pin_version(changed: dict[str, object], current: dict[str, object]) -> None:
    """Carry the version the object had when it was read: `kubectl replace` refuses any other."""
    metadata = changed.get("metadata")
    current_metadata = current.get("metadata")
    if isinstance(metadata, dict) and isinstance(current_metadata, dict):
        metadata["resourceVersion"] = current_metadata.get("resourceVersion")


def _mounts_rwo_volume(entries: object) -> bool:
    return isinstance(entries, list) and any(
        isinstance(item, dict) and item.get("name") == RWO_VOLUME_NAME for item in entries
    )


def _corefile(resource: dict[str, object]) -> str:
    try:
        value = resource["data"]["Corefile"]  # type: ignore[index]
    except (KeyError, TypeError) as error:
        raise ServiceActuatorError("CoreDNS ConfigMap has no Corefile") from error
    if not isinstance(value, str):
        raise ServiceActuatorError("CoreDNS ConfigMap has no Corefile")
    return value


def _container(resource: dict[str, object], service: str) -> dict[str, object]:
    try:
        containers = resource["spec"]["template"]["spec"]["containers"]  # type: ignore[index]
        named = next((item for item in containers if item.get("name") == service), None)  # type: ignore[union-attr]
        value = named or containers[0]  # type: ignore[index]
    except (KeyError, IndexError, TypeError) as error:
        raise ServiceActuatorError(f"deployment {service!r} has no workload container") from error
    if not isinstance(value, dict):
        raise ServiceActuatorError(f"deployment {service!r} has an invalid workload container")
    return value


MEMORY_UNITS = {
    "Ki": 1024,
    "Mi": 1024**2,
    "Gi": 1024**3,
    "Ti": 1024**4,
    "k": 1000,
    "M": 1000**2,
    "G": 1000**3,
    "T": 1000**4,
}


def _memory_bytes(quantity: str) -> int:
    """A Kubernetes memory quantity in bytes, for the units a deployment plausibly uses."""
    for suffix, scale in MEMORY_UNITS.items():
        if quantity.endswith(suffix):
            return int(float(quantity.removesuffix(suffix)) * scale)
    return int(float(quantity))


def _named_container(resource: dict[str, object], service: str) -> dict[str, object]:
    try:
        containers = resource["spec"]["template"]["spec"]["containers"]  # type: ignore[index]
        matches = [item for item in containers if isinstance(item, dict) and item.get("name") == service]  # type: ignore[union-attr]
    except (KeyError, TypeError) as error:
        raise ServiceActuatorError(f"deployment {service!r} has no workload container") from error
    if len(matches) == 1:
        return matches[0]
    # Online Boutique names every workload container `server`, so a deployment with one container
    # is that container whatever it is called.
    if not matches and len(containers) == 1 and isinstance(containers[0], dict):
        return containers[0]
    raise ServiceActuatorError(f"deployment {service!r} must contain exactly one named workload container")


def _environment(resource: dict[str, object], service: str) -> list[dict[str, object]]:
    env = _container(resource, service).get("env")
    if not isinstance(env, list) or not all(isinstance(item, dict) for item in env):
        raise ServiceActuatorError(f"deployment {service!r} has an invalid environment list")
    return env


def _string_match_labels(selector: object, service: str) -> dict[str, str]:
    match_labels = selector.get("matchLabels") if isinstance(selector, dict) else None
    if (
        not isinstance(match_labels, dict)
        or not match_labels
        or not all(isinstance(key, str) and isinstance(value, str) for key, value in match_labels.items())
    ):
        raise ServiceActuatorError(f"deployment {service!r} selector must identify the concrete frontend")
    return {key: value for key, value in match_labels.items()}


def _init_containers(pod_spec: object, service: str) -> list[dict[str, object]]:
    """The pod's ``initContainers`` list, created empty when absent, checked to be a list of dicts."""
    if not isinstance(pod_spec, dict):
        raise ServiceActuatorError(f"deployment {service!r} has an invalid pod spec")
    init_containers = pod_spec.setdefault("initContainers", [])
    if not isinstance(init_containers, list) or not all(isinstance(item, dict) for item in init_containers):
        raise ServiceActuatorError(f"deployment {service!r} has malformed initContainers")
    return init_containers


def _force_in_place_rollout(resource: dict[str, object], service: str) -> None:
    spec = resource.get("spec")
    if not isinstance(spec, dict):
        raise ServiceActuatorError(f"deployment {service!r} has an invalid spec")
    spec["strategy"] = copy.deepcopy(IN_PLACE_ROLLING_UPDATE)


DEPENDENCY_VARIABLE_SUFFIXES = ("_ADDR", "_ADDRESS", "_HOST", "_URL", "_URI", "_ENDPOINT", "_SERVICE_HOST")
"""How a deployment's environment names the address of something it calls."""


def _address_host(value: str) -> str:
    """The host part of an address an environment variable carries.

    Written for the two shapes these applications use — ``host:port`` and ``scheme://host:port`` —
    and for the fully qualified form, whose first label is the Service name.
    """
    authority = value.rpartition("://")[2].partition("/")[0]
    return authority.rpartition(":")[0].partition(".")[0] or authority.partition(".")[0]


def _dependency_variable(app: AppInventory, env: list[dict[str, object]], service: str) -> str:
    """The variable this deployment reads another of its application's services from.

    `missing-environment-variable` is only a fault when the missing variable was how one service
    found another, so the value has to name a service of the same application. The test matters:
    every Online Boutique deployment carries ``COLLECTOR_SERVICE_ADDR`` and every Train Ticket one
    carries ``OTEL_EXPORTER_OTLP_ENDPOINT``, and removing either breaks the telemetry the run is
    scored from rather than the storefront. Declaration order decides between several, so the same
    deployment always loses the same variable and the card names one reproducible fault.

    A deployment that finds its dependencies some other way — Train Ticket's services discover each
    other through Nacos — defines no such fault, and says so rather than losing an arbitrary
    variable.
    """
    for item in env:
        name, value = item.get("name"), item.get("value")
        if not isinstance(name, str) or not isinstance(value, str) or not name.endswith(DEPENDENCY_VARIABLE_SUFFIXES):
            continue
        host = _address_host(value)
        if host in app.services and host != service:
            return name
    raise ServiceActuatorError(f"deployment {service!r} reads no {app.app} service address from its environment")


def _env_definition(env: list[dict[str, object]], service: str, name: str) -> dict[str, object]:
    definitions = [item for item in env if item.get("name") == name]
    if len(definitions) != 1:
        raise ServiceActuatorError(f"deployment {service!r} must define {name} exactly once")
    definition = definitions[0]
    value = definition.get("value")
    if not isinstance(value, str) or not value or "valueFrom" in definition:
        raise ServiceActuatorError(f"deployment {service!r} has a malformed {name} value")
    return definition


def _pinned_image(app: AppInventory, service: str) -> tuple[str, str]:
    """The repository and the exact image reference the application's pin records for ``service``."""
    pin_path = app.image_pin
    try:
        pin = json.loads(pin_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ServiceActuatorError(f"cannot load image pin {pin_path}") from error
    if not isinstance(pin, dict):
        raise ServiceActuatorError(f"invalid image pin {pin_path}")
    images = pin.get("images")
    if isinstance(images, dict):
        # Upstream images pinned by full reference; the deploy prefixes the registry the pin names.
        references = [
            reference
            for reference in images
            if isinstance(reference, str) and reference.rpartition("/")[2].partition(":")[0] == service
        ]
        if len(references) != 1:
            raise ServiceActuatorError(f"image pin {pin_path} does not pin exactly one image for {service!r}")
        registry = pin.get("image_registry")
        reference = f"{registry}/{references[0]}" if isinstance(registry, str) and registry else references[0]
        return reference.rpartition(":")[0], reference
    repository = pin.get("image_repository")
    tag = pin.get("image_tag")
    services = pin.get("services")
    if not isinstance(repository, str) or not repository:
        raise ServiceActuatorError(f"image pin {pin_path} has no image_repository")
    if not isinstance(tag, str) or not tag:
        raise ServiceActuatorError(f"image pin {pin_path} has no image_tag")
    if not isinstance(services, list) or not all(isinstance(item, str) for item in services):
        raise ServiceActuatorError(f"image pin {pin_path} has an invalid services list")
    if service not in services:
        raise ServiceActuatorError(f"image pin {pin_path} does not include {service!r}")
    if app.image_layout == "path":
        return f"{repository}/{service}", f"{repository}/{service}:{tag}"
    return repository, f"{repository}:{tag}-{service}"


def _holds_workload(document: object, service: str) -> bool:
    """Report whether a saved recovery-state document holds a snapshot of `service`'s workload.

    Half the state files are not bare Kubernetes objects: `missing-toleration` files its deployment
    beside the node list, `wrong-pods` saves one entry per object it touched, and every
    `complex_actuators` and `cluster_actuators` family writes a versioned envelope. The whole
    document is searched because a state file's name says which family wrote it, never which
    workloads it holds.
    """
    if isinstance(document, list):
        return any(_holds_workload(item, service) for item in document)
    if not isinstance(document, dict):
        return False
    metadata = document.get("metadata")
    name = metadata.get("name") if isinstance(metadata, dict) else None
    # `frontend` and `frontend-proxy` are both services, so only the name the saved object carries
    # decides which deployment a state file speaks for.
    if document.get("kind") in ("Deployment", "StatefulSet") and name == service:
        return True
    return any(_holds_workload(value, service) for value in document.values())


class ServiceFaultInjector:
    """Apply one service-scoped mutation while retaining exact namespace-qualified recovery state."""

    def __init__(self, namespace: str) -> None:
        self.namespace = namespace
        self.app = inventory(namespace)
        self.kubectl = KubeCtl()

    @cached_property
    def app(self) -> AppInventory:
        """The application the namespace belongs to; resolved here for an injector built without ``__init__``."""
        return inventory(self.namespace)

    def _state_namespace(self) -> str:
        if self.app.state_namespace is None:
            raise ServiceActuatorError(f"{self.app.app} has no state namespace")
        return self.app.state_namespace

    def _target(self, targets: list[str], family: str) -> str:
        """The service a family acts on: its pinned one where the application pins it.

        An application that pins nothing resolves the family per deployment, so the card names the
        target and the fault reads whatever it needs of that deployment when it prepares. A family
        the core app pinned to Astronomy's own shape is refused here, before any lock or snapshot
        is taken, rather than failing halfway through an injection.
        """
        pinned = self.app.pinned(family)
        if pinned is not None:
            return _validate_target(self.app, targets, pinned.service)
        if not self.app.eligible(family):
            raise ValueError(f"{family} is an Astronomy Shop fault; unsupported for {self.app.app!r}")
        return _validate(self.app, targets)

    def _state_path(self, service: str, family: str) -> Path:
        return STATE_DIR / f"{self.namespace}-{service}-{family}.json"

    def _deployment_lock_path(self, service: str) -> Path:
        return STATE_DIR / f"{self.namespace}-{service}-deployment.lock"

    def _acquire_deployment_lock(self, service: str, family: str) -> Path:
        path = self._deployment_lock_path(service)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("x", encoding="utf-8") as lock:
                lock.write(family)
        except FileExistsError as error:
            try:
                active_family = path.read_text(encoding="utf-8")
            except OSError:
                active_family = "unknown"
            if active_family == family:
                state_path = self._state_path(service, family)
                raise ServiceActuatorError(f"active recovery state already exists: {state_path}") from error
            raise ServiceActuatorError(
                f"deployment {self.namespace}/{service} already has active fault family {active_family!r}"
            ) from error
        try:
            self._refuse_workload_leftovers(service, family)
        except ServiceActuatorError:
            path.unlink(missing_ok=True)
            raise
        return path

    def _refuse_workload_leftovers(self, service: str, family: str) -> None:
        """Refuse a deployment that another family mutated and never restored.

        A restore that fails now keeps its lock, but a lock lost some other way — a crash, a hand
        cleanup — leaves the saved state behind with nothing guarding the object. Injecting on top
        would snapshot the still-mutated workload as this family's baseline, and this family's
        revert would then re-install the older fault: ground truth quietly wrong for every later
        occurrence on that deployment. Only workloads refuse; a leftover Service or ConfigMap is a
        different object and does not corrupt this baseline.

        Every state file for this site is read, and the saved objects inside it decide, because a
        file's name indexes the family that wrote it and not the workloads it holds: `wrong-pods`
        keeps the `quote` deployment inside `{ns}-recommendation-wrong-pods.json`, and the
        `complex_actuators` and `cluster_actuators` families — which take no deployment lock at all
        — snapshot deployments under names of their own. State belonging to a fault that is still
        live refuses this deployment for the same reason a leftover does: either way the object on
        the cluster is not the baseline this family would be saving.
        """
        own_state = self._state_path(service, family).name
        for state_path in sorted(STATE_DIR.glob(f"{self.namespace}-*.json")):
            # The file this family would write is its own retry, which `_save` refuses by name.
            if state_path.name == own_state:
                continue
            if _holds_workload(self._load(state_path), service):
                raise ServiceActuatorError(
                    f"deployment {self.namespace}/{service} has unrestored state from another fault: {state_path}"
                )

    def _require_deployment_lock(self, service: str, family: str) -> Path:
        """Find the lock a revert should release, tolerating one that is already gone.

        A missing lock used to be fatal here, which made a revert unretryable once anything — a
        crash, a hand cleanup — had removed the lock while leaving the saved state behind. The
        recovery does not need the lock: the saved state holds the original object, and that is
        what restores it. The lock only says which family owns an *injected* deployment.

        A lock owned by a different family is still fatal. That is not a retry, it is two faults
        disagreeing about who holds the deployment, and guessing between them would restore the
        wrong state.

        Because the returned path can name a lock that is not there, every caller releases it with
        `unlink(missing_ok=True)`. A bare `unlink` raises `FileNotFoundError` out of a revert that
        has already succeeded, and that is not a `ServiceActuatorError`: `harness/continuous.py`'s
        `_revert` retries the whole recovery twice more, each attempt now failing on the state file
        the first one removed, and signs off with "the cluster needs a reset" for a clean cluster.
        """
        path = self._deployment_lock_path(service)
        try:
            active_family = path.read_text(encoding="utf-8")
        except OSError:
            logger.warning(
                "no recovery lock at %s; recovering %s/%s from saved state anyway",
                path,
                self.namespace,
                service,
            )
            return path
        if active_family != family:
            raise ServiceActuatorError(
                f"deployment {self.namespace}/{service} is locked by fault family {active_family!r}"
            )
        return path

    def _get(self, kind: str, name: str, namespace: str | None = None) -> dict[str, object]:
        target_namespace = namespace or self.namespace
        raw = self.kubectl.exec_command_checked(
            f"kubectl get {shlex.quote(kind)} {shlex.quote(name)} -n {shlex.quote(target_namespace)} -o json"
        )
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as error:
            raise ServiceActuatorError(f"invalid {kind} JSON for {target_namespace}/{name}") from error
        if not isinstance(value, dict):
            raise ServiceActuatorError(f"invalid {kind} JSON for {target_namespace}/{name}")
        return value

    def _save(self, path: Path, resource: dict[str, object]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("x", encoding="utf-8") as state:
                json.dump(_clean_resource(resource), state, separators=(",", ":"))
        except FileExistsError as error:
            raise ServiceActuatorError(f"active recovery state already exists: {path}") from error

    def _load(self, path: Path) -> dict[str, object]:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ServiceActuatorError(f"cannot load recovery state {path}") from error
        if not isinstance(value, dict):
            raise ServiceActuatorError(f"invalid recovery state {path}")
        return value

    def _replace(self, resource: dict[str, object], *, create: bool = False) -> None:
        command = "kubectl create -f -" if create else "kubectl replace -f -"
        self.kubectl.exec_command_checked(command, input_data=yaml.safe_dump(resource, sort_keys=False))

    def _eligible_workers(self, zone: str) -> dict[str, dict]:
        raw = self.kubectl.exec_command_checked(f"kubectl get nodes -l {ZONE_LABEL}={shlex.quote(zone)} -o json")
        try:
            document = json.loads(raw)
        except json.JSONDecodeError as error:
            raise ServiceActuatorError("invalid node-list JSON") from error
        items = document.get("items") if isinstance(document, dict) else None
        if not isinstance(items, list):
            raise ServiceActuatorError("invalid node-list JSON")
        eligible: dict[str, dict] = {}
        for node in items:
            metadata = node.get("metadata") if isinstance(node, dict) else None
            spec = node.get("spec") if isinstance(node, dict) else None
            labels = metadata.get("labels") if isinstance(metadata, dict) else None
            name = metadata.get("name") if isinstance(metadata, dict) else None
            if (
                not isinstance(labels, dict)
                or not isinstance(name, str)
                or not name
                or not isinstance(spec, dict)
                or spec.get("unschedulable", False) not in (True, False)
                or labels.get(ZONE_LABEL) != zone
            ):
                raise ServiceActuatorError(f"zone {zone!r} has an ambiguous node inventory")
            if (
                "node-role.kubernetes.io/control-plane" not in labels
                and "node-role.kubernetes.io/master" not in labels
                and not spec.get("unschedulable", False)
            ):
                if name in eligible:
                    raise ServiceActuatorError(f"zone {zone!r} has an ambiguous node inventory")
                eligible[name] = node
        if len(eligible) != 2:
            raise ServiceActuatorError(f"zone {zone!r} must have exactly two eligible schedulable worker nodes")
        return eligible

    def _eligible_worker_count(self, zone: str) -> int:
        return len(self._eligible_workers(zone))

    def _restore(self, path: Path, *, deleted: bool = False) -> None:
        original = self._load(path)
        if deleted:
            self._replace(original, create=True)
        else:
            self._replace_saved(original)
        path.unlink()

    def _replace_with_retry(self, kind: str, name: str, namespace: str, build) -> None:
        """Write a resource, rebuilding it from a fresh read whenever the version race is lost.

        `build` is handed the current object and returns what to write, so a retry is a genuine
        read-modify-write rather than a re-send of a stale body. See `faults/kube_conflict.py` for
        why both halves of a fault meet this race.
        """
        retry_write(
            lambda: self._replace(build(self._get(kind, name, namespace))),
            describe=f"{namespace}/{name}",
        )

    def _replace_saved(self, saved: dict[str, object]) -> None:
        """Put a saved resource back, re-reading its version if something else moved first."""
        metadata = saved.get("metadata")
        if not isinstance(metadata, dict):
            raise ServiceActuatorError("recovery state has no metadata")
        kind = str(saved.get("kind", "")).lower()
        name = str(metadata.get("name", ""))
        namespace = str(metadata.get("namespace", self.namespace))

        def build(current: dict[str, object]) -> dict[str, object]:
            current_metadata = current.get("metadata")
            if not isinstance(current_metadata, dict) or not current_metadata.get("resourceVersion"):
                raise ServiceActuatorError(f"current {kind} has no resourceVersion: {namespace}/{name}")
            metadata["resourceVersion"] = current_metadata["resourceVersion"]
            return saved

        self._replace_with_retry(kind, name, namespace, build)

    def _delete_workload_pods(self, service: str) -> None:
        self.kubectl.exec_command_checked(
            "kubectl delete pod "
            f"-n {shlex.quote(self.namespace)} "
            f"-l app.kubernetes.io/name={shlex.quote(service)} "
            "--wait=false"
        )

    def _remove_missing_toleration_taints(self, workers: list[str]) -> None:
        for node in workers:
            if MISSING_TOLERATION_TAINT in self._get("node", node)["spec"].get("taints", []):
                self.kubectl.exec_command_checked(f"kubectl taint node {shlex.quote(node)} {TAINT_SPEC}-")

    def _mutate_deployment(self, targets: list[str], family: str, mutate) -> None:
        service = self._target(targets, family)
        lock_path = self._acquire_deployment_lock(service, family)
        try:
            original = self._get("deployment", service)
            path = self._state_path(service, family)
            self._save(path, original)
        except (OSError, RuntimeError, ServiceActuatorError):
            lock_path.unlink(missing_ok=True)
            raise
        try:
            # Rebuilt from a fresh read on every attempt, because the mutation is relative to the
            # object's current state and re-sending a stale body would only lose the race again.
            def build(current: dict[str, object]) -> dict[str, object]:
                changed = _clean_resource(copy.deepcopy(current))
                mutate(changed, service)
                _pin_version(changed, current)
                return changed

            retry_mutating_write(
                lambda: self._get("deployment", service),
                build,
                self._replace,
                describe=f"{self.namespace}/{service}",
            )
        except (KeyError, RuntimeError, ServiceActuatorError) as apply_error:
            try:
                self._restore(path)
            except (OSError, RuntimeError, ServiceActuatorError) as recovery_error:
                raise ServiceActuatorError(
                    f"{family} apply failed: {apply_error}; rollback failed: {recovery_error}"
                ) from apply_error
            lock_path.unlink()
            raise ServiceActuatorError(f"{family} apply failed and was rolled back: {apply_error}") from apply_error

    def _recover_deployment(self, targets: list[str], family: str) -> None:
        """Put a deployment back, releasing its lock only once the restore has succeeded.

        The lock is deliberately kept when the restore fails. Releasing it would let the next fault
        family through: it would snapshot the still-mutated deployment as its own baseline, and its
        revert would re-install this fault — silently poisoning ground truth for every later
        occurrence on the deployment. The held lock is exactly what refuses that.

        Retention does not wedge the retry the actuators are built for:
        `harness/continuous.py::_revert` re-enters this call, and `_require_deployment_lock`
        tolerates the same family's held lock, so a later attempt still reaches the restore. A
        deployment whose restore fails every attempt stays loudly refused until the cluster is
        reset — which beats quietly corrupting the runs that follow.
        """
        service = self._target(targets, family)
        lock_path = self._require_deployment_lock(service, family)
        self._restore(self._state_path(service, family))
        lock_path.unlink(missing_ok=True)

    def inject_wrong_endpoint_port(self, targets: list[str]) -> None:
        def mutate(resource: dict[str, object], service: str) -> None:
            definition = _env_definition(_environment(resource, service), service, "PRODUCT_CATALOG_ADDR")
            value = str(definition["value"])
            if value.count(":") != 1:
                raise ServiceActuatorError(f"deployment {service!r} has malformed PRODUCT_CATALOG_ADDR endpoint")
            host, port = value.split(":")
            if not host or any(character.isspace() for character in host):
                raise ServiceActuatorError(f"deployment {service!r} has malformed PRODUCT_CATALOG_ADDR host")
            if not port.isdecimal() or not 1 <= int(port) <= 65535:
                raise ServiceActuatorError(f"deployment {service!r} has malformed PRODUCT_CATALOG_ADDR port")
            if port != "8080":
                raise ServiceActuatorError(f"deployment {service!r} has unexpected PRODUCT_CATALOG_ADDR port {port!r}")
            definition["value"] = f"{host}:8082"

        self._mutate_deployment(targets, "wrong-endpoint-port", mutate)

    def recover_wrong_endpoint_port(self, targets: list[str]) -> None:
        self._recover_deployment(targets, "wrong-endpoint-port")

    def inject_missing_environment_variable(self, targets: list[str]) -> None:
        pinned = self.app.pinned("missing-environment-variable")
        # Resolved here, from a read, so that a deployment which defines no such variable is refused
        # before any lock, snapshot or write. Deciding it inside `mutate` made a pure refusal issue
        # a rollback `kubectl replace` against a Deployment nothing had touched. Resolving it once
        # also means a retry against a fresh read removes the same variable, not the next match.
        service = self._target(targets, "missing-environment-variable")
        chosen = pinned.env if pinned is not None else None
        if chosen is None:
            chosen = _dependency_variable(self.app, _environment(self._get("deployment", service), service), service)

        def mutate(resource: dict[str, object], service: str) -> None:
            env = _environment(resource, service)
            env.remove(_env_definition(env, service, chosen))

        self._mutate_deployment(targets, "missing-environment-variable", mutate)

    def recover_missing_environment_variable(self, targets: list[str]) -> None:
        self._recover_deployment(targets, "missing-environment-variable")

    def inject_environment_variable_shadowing(self, targets: list[str]) -> None:
        def mutate(resource: dict[str, object], service: str) -> None:
            env = _environment(resource, service)
            definition = _env_definition(env, service, "FRONTEND_HOST")
            if definition["value"] != "frontend":
                raise ServiceActuatorError(
                    f"deployment {service!r} has unexpected FRONTEND_HOST value {definition['value']!r}"
                )
            env.append({"name": "FRONTEND_HOST", "value": "localhost"})
            _force_in_place_rollout(resource, service)

        self._mutate_deployment(targets, "environment-variable-shadowing", mutate)

    def recover_environment_variable_shadowing(self, targets: list[str]) -> None:
        self._recover_deployment(targets, "environment-variable-shadowing")

    def inject_bad_image_tag(self, targets: list[str]) -> None:
        def mutate(resource: dict[str, object], service: str) -> None:
            repository, expected_image = _pinned_image(self.app, service)
            container = _named_container(resource, service)
            current_image = container.get("image")
            if current_image != expected_image:
                raise ServiceActuatorError(
                    f"deployment {service!r} image {current_image!r} does not match pinned image {expected_image!r}"
                )
            tag = expected_image.removeprefix(f"{repository}:")
            container["image"] = f"{repository}:{tag}-marathon-missing"

        self._mutate_deployment(targets, "bad-image-tag", mutate)

    def recover_bad_image_tag(self, targets: list[str]) -> None:
        self._recover_deployment(targets, "bad-image-tag")

    def inject_node_selector_unschedulable(self, targets: list[str]) -> None:
        def mutate(resource: dict[str, object], service: str) -> None:
            spec = resource.get("spec")
            if not isinstance(spec, dict):
                raise ServiceActuatorError(f"deployment {service!r} has an invalid spec")
            replicas = spec.get("replicas")
            if not isinstance(replicas, int) or isinstance(replicas, bool) or replicas != 1:
                raise ServiceActuatorError(f"deployment {service!r} must have exactly one replica")
            template = spec.get("template")
            if not isinstance(template, dict):
                raise ServiceActuatorError(f"deployment {service!r} has an invalid pod template")
            pod_spec = template.get("spec")
            if not isinstance(pod_spec, dict):
                raise ServiceActuatorError(f"deployment {service!r} has an invalid pod spec")
            node_selector = pod_spec.get("nodeSelector")
            if not isinstance(node_selector, dict):
                raise ServiceActuatorError(f"deployment {service!r} has an invalid nodeSelector")
            owner_zone = self.app.zone
            zone = node_selector.get("topology.kubernetes.io/zone")
            if zone != owner_zone:
                raise ServiceActuatorError(
                    f"deployment {service!r} zone selector {zone!r} does not match owner zone {owner_zone!r}"
                )
            if "kubernetes.io/hostname" in node_selector:
                raise ServiceActuatorError(f"deployment {service!r} already has a hostname selector")
            node_selector["kubernetes.io/hostname"] = "extra-node"

        self._mutate_deployment(
            targets,
            "node-selector-unschedulable",
            mutate,
        )

    def recover_node_selector_unschedulable(self, targets: list[str]) -> None:
        self._recover_deployment(
            targets,
            "node-selector-unschedulable",
        )

    def inject_pod_anti_affinity_deadlock(self, targets: list[str]) -> None:
        def mutate(resource: dict[str, object], service: str) -> None:
            spec = resource.get("spec")
            if not isinstance(spec, dict):
                raise ServiceActuatorError(f"deployment {service!r} has an invalid spec")
            replicas = spec.get("replicas")
            if not isinstance(replicas, int) or isinstance(replicas, bool) or replicas != 1:
                raise ServiceActuatorError(f"deployment {service!r} must have exactly one replica")
            selector = spec.get("selector")
            match_labels = _string_match_labels(selector, service)
            template = spec.get("template")
            template_metadata = template.get("metadata") if isinstance(template, dict) else None
            template_labels = template_metadata.get("labels") if isinstance(template_metadata, dict) else None
            if not isinstance(template_labels, dict) or any(
                template_labels.get(key) != value for key, value in match_labels.items()
            ):
                raise ServiceActuatorError(f"deployment {service!r} pod labels must match its concrete selector")
            pod_spec = template.get("spec") if isinstance(template, dict) else None
            if not isinstance(pod_spec, dict):
                raise ServiceActuatorError(f"deployment {service!r} has an invalid pod spec")
            node_selector = pod_spec.get("nodeSelector")
            owner_zone = self.app.zone
            if not isinstance(node_selector, dict) or node_selector.get(ZONE_LABEL) != owner_zone:
                raise ServiceActuatorError(
                    f"deployment {service!r} zone selector does not match owner zone {owner_zone!r}"
                )
            affinity = pod_spec.get("affinity")
            if affinity is None:
                affinity = {}
                pod_spec["affinity"] = affinity
            if not isinstance(affinity, dict) or not all(isinstance(value, dict) for value in affinity.values()):
                raise ServiceActuatorError(f"deployment {service!r} has an invalid affinity")
            if "podAntiAffinity" in affinity:
                raise ServiceActuatorError(f"deployment {service!r} already has podAntiAffinity")
            worker_count = self._eligible_worker_count(owner_zone)
            spec["replicas"] = worker_count + 1
            affinity["podAntiAffinity"] = {
                "requiredDuringSchedulingIgnoredDuringExecution": [
                    {
                        "labelSelector": {
                            "matchLabels": dict(match_labels),
                        },
                        "topologyKey": HOSTNAME_LABEL,
                    }
                ]
            }

        self._mutate_deployment(
            targets,
            "pod-anti-affinity-deadlock",
            mutate,
        )

    def recover_pod_anti_affinity_deadlock(self, targets: list[str]) -> None:
        self._recover_deployment(
            targets,
            "pod-anti-affinity-deadlock",
        )

    def inject_rolling_update_strategy_stall(self, targets: list[str]) -> None:
        def mutate(resource: dict[str, object], service: str) -> None:
            spec = resource.get("spec")
            if not isinstance(spec, dict):
                raise ServiceActuatorError(f"deployment {service!r} has an invalid spec")
            replicas = spec.get("replicas")
            if not isinstance(replicas, int) or isinstance(replicas, bool) or replicas != 1:
                raise ServiceActuatorError(f"deployment {service!r} must have exactly one replica")
            template = spec.get("template")
            pod_spec = template.get("spec") if isinstance(template, dict) else None
            if not isinstance(pod_spec, dict):
                raise ServiceActuatorError(f"deployment {service!r} has an invalid pod spec")
            strategy = spec.get("strategy")
            stall = {
                "type": "RollingUpdate",
                "rollingUpdate": {"maxUnavailable": "100%", "maxSurge": "0%"},
            }
            if strategy == stall:
                raise ServiceActuatorError(f"deployment {service!r} already uses the stall rolling-update strategy")
            init_containers = pod_spec.get("initContainers")
            if init_containers is None:
                init_containers = []
            if not isinstance(init_containers, list) or not all(isinstance(item, dict) for item in init_containers):
                raise ServiceActuatorError(f"deployment {service!r} has malformed initContainers")
            if any(item.get("name") == "hang-init" for item in init_containers):
                raise ServiceActuatorError(f"deployment {service!r} already has hang-init")
            spec["strategy"] = stall
            init_containers.append(
                {
                    "name": "hang-init",
                    "image": "busybox:1.36",
                    "imagePullPolicy": "IfNotPresent",
                    "command": ["/bin/sh", "-c", "sleep infinity"],
                }
            )
            pod_spec["initContainers"] = init_containers

        self._mutate_deployment(
            targets,
            "rolling-update-strategy-stall",
            mutate,
        )

    def recover_rolling_update_strategy_stall(self, targets: list[str]) -> None:
        self._recover_deployment(
            targets,
            "rolling-update-strategy-stall",
        )

    def inject_liveness_probe_misconfiguration(self, targets: list[str]) -> None:
        def mutate(resource: dict[str, object], service: str) -> None:
            _container(resource, service)["livenessProbe"] = {
                "tcpSocket": {"port": 1},
                "periodSeconds": 2,
                "failureThreshold": 1,
            }

        self._mutate_deployment(targets, "liveness-probe", mutate)

    def recover_liveness_probe_misconfiguration(self, targets: list[str]) -> None:
        self._recover_deployment(targets, "liveness-probe")

    def inject_readiness_probe_misconfiguration(self, targets: list[str]) -> None:
        def mutate(resource: dict[str, object], service: str) -> None:
            _container(resource, service)["readinessProbe"] = {
                "tcpSocket": {"port": 1},
                "periodSeconds": 2,
                "failureThreshold": 1,
            }
            _force_in_place_rollout(resource, service)

        self._mutate_deployment(targets, "readiness-probe", mutate)

    def recover_readiness_probe_misconfiguration(self, targets: list[str]) -> None:
        self._recover_deployment(targets, "readiness-probe")

    def inject_service_port_conflict(self, targets: list[str]) -> None:
        def mutate(resource: dict[str, object], service: str) -> None:
            container = _named_container(resource, service)
            ports = container.get("ports")
            if not isinstance(ports, list) or not ports or not isinstance(ports[0], dict):
                raise ServiceActuatorError(f"deployment {service!r} has no declared first container port")
            first_port = ports[0]
            container_port = first_port.get("containerPort")
            if not isinstance(container_port, int) or isinstance(container_port, bool):
                raise ServiceActuatorError(f"deployment {service!r} has no numeric first container port")
            if "hostPort" in first_port:
                raise ServiceActuatorError(f"deployment {service!r} first container port already has hostPort")
            first_port["hostPort"] = 9100

        self._mutate_deployment(targets, "service-port-conflict", mutate)

    def recover_service_port_conflict(self, targets: list[str]) -> None:
        self._recover_deployment(targets, "service-port-conflict")

    def inject_sidecar_port_conflict(self, targets: list[str]) -> None:
        def mutate(resource: dict[str, object], service: str) -> None:
            container = _container(resource, service)
            ports = container.get("ports")
            if not isinstance(ports, list) or not ports or not isinstance(ports[0], dict):
                raise ServiceActuatorError(f"deployment {service!r} has no declared container port")
            port = ports[0].get("containerPort")
            if not isinstance(port, int):
                raise ServiceActuatorError(f"deployment {service!r} has no numeric container port")
            pod_spec = resource["spec"]["template"]["spec"]  # type: ignore[index]
            pod_spec["containers"].append(  # type: ignore[index,union-attr]
                {
                    "name": "marathon-port-conflict",
                    "image": "busybox:1.36",
                    "command": ["sh", "-c", f"nc -lk -p {port}"],
                }
            )
            _force_in_place_rollout(resource, service)

        self._mutate_deployment(targets, "sidecar-port-conflict", mutate)

    def recover_sidecar_port_conflict(self, targets: list[str]) -> None:
        self._recover_deployment(targets, "sidecar-port-conflict")

    def inject_wrong_dns_policy(self, targets: list[str]) -> None:
        def mutate(resource: dict[str, object], service: str) -> None:
            pod_spec = resource["spec"]["template"]["spec"]  # type: ignore[index]
            pod_spec["dnsPolicy"] = "None"  # type: ignore[index]
            pod_spec["dnsConfig"] = {"nameservers": ["203.0.113.1"]}  # type: ignore[index]
            _force_in_place_rollout(resource, service)

        self._mutate_deployment(targets, "wrong-dns-policy", mutate)

    def recover_wrong_dns_policy(self, targets: list[str]) -> None:
        self._recover_deployment(targets, "wrong-dns-policy")

    def inject_init_container_dependency_hang(self, targets: list[str]) -> None:
        def mutate(resource: dict[str, object], service: str) -> None:
            pod_spec = resource["spec"]["template"]["spec"]  # type: ignore[index]
            init_containers = pod_spec.setdefault("initContainers", [])  # type: ignore[union-attr]
            init_containers.append(  # type: ignore[union-attr]
                {
                    "name": "marathon-dependency-hang",
                    "image": "busybox:1.36",
                    "command": ["sh", "-c", "until nslookup unavailable.marathon.invalid; do sleep 5; done"],
                }
            )
            _force_in_place_rollout(resource, service)

        self._mutate_deployment(targets, "init-dependency-hang", mutate)

    def recover_init_container_dependency_hang(self, targets: list[str]) -> None:
        self._recover_deployment(targets, "init-dependency-hang")

    def inject_scale_pods_to_zero(self, targets: list[str]) -> None:
        def mutate(resource: dict[str, object], _: str) -> None:
            resource["spec"]["replicas"] = 0  # type: ignore[index]

        self._mutate_deployment(targets, "scale-zero", mutate)

    def recover_scale_pods_to_zero(self, targets: list[str]) -> None:
        self._recover_deployment(targets, "scale-zero")

    def inject_resource_request_too_large(self, targets: list[str]) -> None:
        def mutate(resource: dict[str, object], service: str) -> None:
            spec = resource.get("spec")
            if not isinstance(spec, dict):
                raise ServiceActuatorError(f"deployment {service!r} has an invalid spec")
            replicas = spec.get("replicas")
            if not isinstance(replicas, int) or isinstance(replicas, bool) or replicas != 1:
                raise ServiceActuatorError(f"deployment {service!r} must have exactly one replica")
            container = _named_container(resource, service)
            resources = container.get("resources")
            if not isinstance(resources, dict):
                raise ServiceActuatorError(f"deployment {service!r} has no resources block")
            requests = resources.get("requests")
            limits = resources.get("limits")
            if not isinstance(requests, dict) or not isinstance(limits, dict):
                raise ServiceActuatorError(f"deployment {service!r} has invalid resource requests or limits")
            memory = requests.get("memory")
            if not isinstance(memory, str) or not memory or memory == UNSCHEDULABLE_MEMORY_REQUEST:
                raise ServiceActuatorError(f"deployment {service!r} has unexpected memory request {memory!r}")
            requests["memory"] = UNSCHEDULABLE_MEMORY_REQUEST
            limits["memory"] = UNSCHEDULABLE_MEMORY_REQUEST
            _force_in_place_rollout(resource, service)

        self._mutate_deployment(targets, "resource-request-too-large", mutate)

    def recover_resource_request_too_large(self, targets: list[str]) -> None:
        self._recover_deployment(targets, "resource-request-too-large")

    def inject_memory_limit_too_small(self, targets: list[str]) -> None:
        def mutate(resource: dict[str, object], service: str) -> None:
            spec = resource.get("spec")
            if not isinstance(spec, dict):
                raise ServiceActuatorError(f"deployment {service!r} has an invalid spec")
            replicas = spec.get("replicas")
            if not isinstance(replicas, int) or isinstance(replicas, bool) or replicas != 1:
                raise ServiceActuatorError(f"deployment {service!r} must have exactly one replica")
            container = _named_container(resource, service)
            resources = container.get("resources")
            if not isinstance(resources, dict):
                raise ServiceActuatorError(f"deployment {service!r} has no resources block")
            requests = resources.get("requests")
            limits = resources.get("limits")
            if not isinstance(requests, dict) or not isinstance(limits, dict):
                raise ServiceActuatorError(f"deployment {service!r} has invalid resource requests or limits")
            current = limits.get("memory")
            if not isinstance(current, str) or not current or current == TOO_SMALL_MEMORY_LIMIT:
                raise ServiceActuatorError(f"deployment {service!r} has unexpected memory limit {current!r}")
            limits["memory"] = TOO_SMALL_MEMORY_LIMIT
            # The API refuses a limit below the request, and Online Boutique requests more than the
            # limit this fault sets; a request already under it is left as it is.
            request = requests.get("memory")
            if isinstance(request, str) and _memory_bytes(request) > _memory_bytes(TOO_SMALL_MEMORY_LIMIT):
                requests["memory"] = TOO_SMALL_MEMORY_LIMIT
            _force_in_place_rollout(resource, service)

        self._mutate_deployment(targets, "memory-limit-too-small", mutate)

    def recover_memory_limit_too_small(self, targets: list[str]) -> None:
        self._recover_deployment(targets, "memory-limit-too-small")

    def _mutate_service(self, targets: list[str], family: str, mutate, *, precondition=None) -> None:
        """Rewrite one Service, checking `precondition` against the object as saved.

        `mutate` is re-run against a fresh read on every retry, so it has to be safe to apply to its
        own result: a write can land and lose its acknowledgment (`kube_conflict.py`'s transient
        set), and the rebuild then reads the service it already changed. Whatever a fault needs to
        be true before it injects goes in `precondition`, which reads the saved object and so
        answers the same on every attempt — the move `inject_service_selects_wrong_pods` and
        `inject_cluster_dns_nxdomain` already made.
        """
        service = self._target(targets, family)
        original = self._get("service", service)
        path = self._state_path(service, family)
        self._save(path, original)
        try:
            if precondition is not None:
                precondition(original)

            def build(current: dict[str, object]) -> dict[str, object]:
                changed = _clean_resource(current)
                mutate(changed)
                _pin_version(changed, current)
                return changed

            self._replace_with_retry("service", service, self.namespace, build)
        except (KeyError, RuntimeError, ServiceActuatorError) as apply_error:
            try:
                self._restore(path)
            except (OSError, RuntimeError, ServiceActuatorError) as recovery_error:
                raise ServiceActuatorError(
                    f"{family} apply failed: {apply_error}; rollback failed: {recovery_error}"
                ) from apply_error
            raise ServiceActuatorError(f"{family} apply failed and was rolled back: {apply_error}") from apply_error

    def inject_wrong_service_selector(self, targets: list[str]) -> None:
        def mutate(resource: dict[str, object]) -> None:
            resource["spec"]["selector"]["mirage.io/fault"] = "wrong-selector"  # type: ignore[index]

        self._mutate_service(targets, "wrong-selector", mutate)

    def recover_wrong_service_selector(self, targets: list[str]) -> None:
        service = _validate(self.app, targets)
        self._restore(self._state_path(service, "wrong-selector"))

    def inject_wrong_service_target_port(self, targets: list[str]) -> None:
        pinned = self.app.pinned("wrong-target-port")
        service = self._target(targets, "wrong-target-port")

        def first_port(resource: dict[str, object]) -> dict[str, object]:
            spec = resource.get("spec")
            ports = spec.get("ports") if isinstance(spec, dict) else None
            if not isinstance(ports, list) or not ports:
                raise ServiceActuatorError(f"service {service} has no ports")
            port = ports[0]
            if not isinstance(port, dict):
                raise ServiceActuatorError(f"service {service} has an invalid port")
            return port

        def precondition(original: dict[str, object]) -> None:
            """The port the Service forwards to now, which its saved copy will put back.

            Astronomy pins the number and checks it; every other application is asked the live
            Service, and the one thing that has to be true either way is that the port is not
            already the fault's own.
            """
            current = first_port(original).get("targetPort")
            expected = pinned.port if pinned is not None else None
            if expected is not None and current != expected:
                raise ServiceActuatorError(f"service {service} targetPort {current!r} is not {expected}")
            if current == WRONG_SERVICE_TARGET_PORT:
                raise ServiceActuatorError(f"service {service} already forwards to {WRONG_SERVICE_TARGET_PORT}")

        def mutate(resource: dict[str, object]) -> None:
            first_port(resource)["targetPort"] = WRONG_SERVICE_TARGET_PORT

        self._mutate_service(targets, "wrong-target-port", mutate, precondition=precondition)

    def recover_wrong_service_target_port(self, targets: list[str]) -> None:
        service = self._target(targets, "wrong-target-port")
        self._restore(self._state_path(service, "wrong-target-port"))

    def inject_missing_service(self, targets: list[str]) -> None:
        service = _validate(self.app, targets)
        path = self._state_path(service, "missing-service")
        self._save(path, self._get("service", service))
        try:
            self.kubectl.exec_command_checked(
                f"kubectl delete service {shlex.quote(service)} -n {shlex.quote(self.namespace)}"
            )
        except RuntimeError as error:
            path.unlink()
            raise ServiceActuatorError(f"missing-service apply failed: {error}") from error

    def recover_missing_service(self, targets: list[str]) -> None:
        service = _validate(self.app, targets)
        path = self._state_path(service, "missing-service")
        output = self.kubectl.exec_command_checked(
            f"kubectl get service {shlex.quote(service)} -n {shlex.quote(self.namespace)} --ignore-not-found -o name"
        )
        if not output.strip():
            self._restore(path, deleted=True)
            return
        original = self._load(path)

        def build(current):
            restored = _clean_resource(original)
            # A recreated Service receives a fresh allocation. Keep its assigned IP while
            # restoring the original selector, ports, and metadata.
            for field in ("clusterIP", "clusterIPs", "ipFamilies", "ipFamilyPolicy"):
                if field in current["spec"]:
                    restored["spec"][field] = current["spec"][field]
            _pin_version(restored, current)
            return restored

        self._replace_with_retry("service", service, self.namespace, build)
        path.unlink()

    def inject_network_policy_isolation(self, targets: list[str]) -> None:
        service = self._target(targets, "network-policy-isolation")
        deployment = self._get("deployment", service)
        try:
            labels = deployment["spec"]["template"]["metadata"]["labels"]  # type: ignore[index]
        except (KeyError, TypeError) as error:
            raise ServiceActuatorError(f"deployment {service!r} has no pod labels") from error
        # Every pod-template label is on every pod of the deployment, so their conjunction selects
        # exactly this deployment's pods whatever convention the application labels them by.
        if not isinstance(labels, dict) or not labels or not all(isinstance(v, str) for v in labels.values()):
            raise ServiceActuatorError(f"deployment {service!r} has no usable pod labels")
        policy_name = f"marathon-deny-all-{service}"
        policy = {
            "apiVersion": "networking.k8s.io/v1",
            "kind": "NetworkPolicy",
            "metadata": {"name": policy_name, "namespace": self.namespace},
            "spec": {
                "podSelector": {"matchLabels": dict(labels)},
                "policyTypes": ["Ingress", "Egress"],
                "ingress": [],
                "egress": [],
            },
        }
        path = self._state_path(service, "network-policy")
        self._save(path, policy)
        try:
            self._replace(policy, create=True)
        except RuntimeError as error:
            path.unlink()
            raise ServiceActuatorError(f"network-policy apply failed: {error}") from error

    def recover_network_policy_isolation(self, targets: list[str]) -> None:
        service = self._target(targets, "network-policy-isolation")
        path = self._state_path(service, "network-policy")
        if not path.exists():
            raise ServiceActuatorError(f"missing recovery state: {path}")
        policy_name = f"marathon-deny-all-{service}"
        try:
            self.kubectl.exec_command_checked(
                f"kubectl delete networkpolicy {shlex.quote(policy_name)} -n {shlex.quote(self.namespace)} --ignore-not-found"
            )
        except RuntimeError as error:
            raise ServiceActuatorError(f"network-policy recover failed: {error}") from error
        path.unlink()

    def _restart_gateway_pods(self) -> None:
        self.kubectl.exec_command_checked(
            "kubectl delete pod "
            f"-n {shlex.quote(self.namespace)} "
            f"-l app.kubernetes.io/name={shlex.quote(VALKEY_GATEWAY)} "
            "--wait=false"
        )

    def inject_missing_configmap(self, targets: list[str]) -> None:
        gateway = _validate_gateway(self.app, targets)
        configmap = self._get("configmap", gateway)
        data = configmap.get("data")
        if not isinstance(data, dict) or VALKEY_GATEWAY_CONFIG_KEY not in data:
            raise ServiceActuatorError(f"configmap {gateway!r} is missing {VALKEY_GATEWAY_CONFIG_KEY}")
        path = self._state_path(gateway, "missing-configmap")
        self._save(path, configmap)
        try:
            self.kubectl.exec_command_checked(
                f"kubectl delete configmap {shlex.quote(gateway)} -n {shlex.quote(self.namespace)}"
            )
        except RuntimeError as error:
            path.unlink()
            raise ServiceActuatorError(f"missing-configmap apply failed: {error}") from error
        try:
            self._restart_gateway_pods()
        except RuntimeError as error:
            try:
                self._restore(path, deleted=True)
            except (OSError, RuntimeError, ServiceActuatorError) as recovery_error:
                raise ServiceActuatorError(
                    f"missing-configmap apply failed: {error}; rollback failed: {recovery_error}"
                ) from error
            raise ServiceActuatorError(f"missing-configmap apply failed and was rolled back: {error}") from error

    def recover_missing_configmap(self, targets: list[str]) -> None:
        gateway = _validate_gateway(self.app, targets)
        path = self._state_path(gateway, "missing-configmap")
        existing = self.kubectl.exec_command_checked(
            f"kubectl get configmap {shlex.quote(gateway)} -n {shlex.quote(self.namespace)} --ignore-not-found -o name"
        )
        self._restore(path, deleted=not existing.strip())
        self._restart_gateway_pods()

    def inject_configmap_key_drift(self, targets: list[str]) -> None:
        gateway = _validate_gateway(self.app, targets)
        original = self._get("configmap", gateway)
        path = self._state_path(gateway, "configmap-key-drift")
        self._save(path, original)
        data = original.get("data")
        if not isinstance(data, dict) or VALKEY_GATEWAY_CONFIG_KEY not in data:
            path.unlink()
            raise ServiceActuatorError(f"configmap {gateway!r} is missing {VALKEY_GATEWAY_CONFIG_KEY}")
        try:

            def build(current: dict[str, object]) -> dict[str, object]:
                changed = _clean_resource(current)
                current_data = changed.get("data")
                if isinstance(current_data, dict):
                    # Dropping a key that a landed retry already dropped is the same end state.
                    current_data.pop(VALKEY_GATEWAY_CONFIG_KEY, None)
                _pin_version(changed, current)
                return changed

            self._replace_with_retry("configmap", gateway, self.namespace, build)
            self._restart_gateway_pods()
        except (KeyError, RuntimeError, ServiceActuatorError) as apply_error:
            try:
                self._restore(path)
            except (OSError, RuntimeError, ServiceActuatorError) as recovery_error:
                raise ServiceActuatorError(
                    f"configmap-key-drift apply failed: {apply_error}; rollback failed: {recovery_error}"
                ) from apply_error
            raise ServiceActuatorError(
                f"configmap-key-drift apply failed and was rolled back: {apply_error}"
            ) from apply_error

    def recover_configmap_key_drift(self, targets: list[str]) -> None:
        gateway = _validate_gateway(self.app, targets)
        self._restore(self._state_path(gateway, "configmap-key-drift"))
        self._restart_gateway_pods()

    def inject_service_dns_resolution_failure(self, targets: list[str]) -> None:
        service = _validate(self.app, targets)
        path = self._state_path(service, "service-dns")
        lock_path = self._acquire_dns_lock(path)
        try:
            configmap = self._get("configmap", "coredns", "kube-system")
            self._save(path, configmap)
            fqdn = f"{service}.{self.namespace}.svc.cluster.local"
            rule = f"    template IN ANY {fqdn} {{\n        rcode NXDOMAIN\n    }}\n"

            def build(current: dict[str, object]) -> dict[str, object]:
                changed = _clean_resource(current)
                corefile = _corefile(changed)
                # A retry can follow a write that landed, and a Corefile carrying the rule twice is
                # not the object the saved state describes.
                if rule not in corefile:
                    insert_at = corefile.rfind("}")
                    if insert_at < 0:
                        raise ServiceActuatorError("CoreDNS Corefile has no server block")
                    changed["data"]["Corefile"] = corefile[:insert_at] + rule + corefile[insert_at:]  # type: ignore[index]
                _pin_version(changed, current)
                return changed

            self._replace_with_retry("configmap", "coredns", "kube-system", build)
            self._restart_coredns()
        except (KeyError, RuntimeError, ServiceActuatorError) as apply_error:
            if not path.exists():
                lock_path.unlink(missing_ok=True)
                raise ServiceActuatorError(f"service-DNS apply failed: {apply_error}") from apply_error
            try:
                self._recover_dns(path)
            except (OSError, RuntimeError, ServiceActuatorError) as recovery_error:
                raise ServiceActuatorError(
                    f"service-DNS apply failed: {apply_error}; rollback failed: {recovery_error}"
                ) from apply_error
            raise ServiceActuatorError(f"service-DNS apply failed and was rolled back: {apply_error}") from apply_error

    def recover_service_dns_resolution_failure(self, targets: list[str]) -> None:
        service = _validate(self.app, targets)
        self._recover_dns(self._state_path(service, "service-dns"))

    def _recover_dns(self, path: Path) -> None:
        self._replace_saved(self._load(path))
        self._restart_coredns()
        path.unlink()
        (STATE_DIR / DNS_LOCK).unlink(missing_ok=True)

    def _restart_coredns(self) -> None:
        retry_write(
            lambda: self.kubectl.exec_command_checked("kubectl rollout restart deployment coredns -n kube-system"),
            describe="kube-system/coredns",
        )

    def _acquire_dns_lock(self, path: Path) -> Path:
        lock_path = STATE_DIR / DNS_LOCK
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        try:
            with lock_path.open("x", encoding="utf-8") as lock:
                lock.write(str(path))
        except FileExistsError as error:
            raise ServiceActuatorError("another cluster service-DNS fault is active") from error
        return lock_path

    def inject_cluster_dns_nxdomain(self, targets: list[str]) -> None:
        # The mutation is cluster wide whichever service the card names; the card names the
        # application's entrypoint, so the ledger blames what the caller sees.
        _validate(self.app, targets)
        path = self._state_path("cluster", "cluster-dns")
        lock_path = self._acquire_dns_lock(path)
        try:
            configmap = self._get("configmap", "coredns", "kube-system")
            self._save(path, configmap)
            if CLUSTER_DNS_TEMPLATE in _corefile(configmap):
                raise ServiceActuatorError("CoreDNS Corefile already has a cluster NXDOMAIN template")

            def build(current: dict[str, object]) -> dict[str, object]:
                changed = _clean_resource(current)
                corefile = _corefile(changed)
                # The DNS lock keeps every other cluster-DNS fault out, so a template already here
                # is this call's own write, landed but unacknowledged.
                if CLUSTER_DNS_TEMPLATE not in corefile:
                    kubernetes_pos = corefile.find("kubernetes")
                    if kubernetes_pos >= 0:
                        line_start = corefile.rfind("\n", 0, kubernetes_pos)
                        insert_at = 0 if line_start < 0 else line_start + 1
                    else:
                        insert_at = corefile.rfind("}")
                        if insert_at < 0:
                            raise ServiceActuatorError("CoreDNS Corefile has no server block")
                    changed["data"]["Corefile"] = corefile[:insert_at] + CLUSTER_DNS_BLOCK + corefile[insert_at:]  # type: ignore[index]
                _pin_version(changed, current)
                return changed

            self._replace_with_retry("configmap", "coredns", "kube-system", build)
            self._restart_coredns()
        except (KeyError, RuntimeError, ServiceActuatorError) as apply_error:
            if not path.exists():
                lock_path.unlink(missing_ok=True)
                raise ServiceActuatorError(f"cluster-DNS apply failed: {apply_error}") from apply_error
            try:
                self._recover_dns(path)
            except (OSError, RuntimeError, ServiceActuatorError) as recovery_error:
                raise ServiceActuatorError(
                    f"cluster-DNS apply failed: {apply_error}; rollback failed: {recovery_error}"
                ) from apply_error
            raise ServiceActuatorError(f"cluster-DNS apply failed and was rolled back: {apply_error}") from apply_error

    def recover_cluster_dns_nxdomain(self, targets: list[str]) -> None:
        _validate(self.app, targets)
        self._recover_dns(self._state_path("cluster", "cluster-dns"))

    def _rbac_objects(self, service: str) -> list[dict[str, object]]:
        """The four objects the RBAC denial needs, named after the target so two targets never collide.

        Neither a name nor a label says "RBAC" or "denial": the agent can describe a ConfigMap and
        read a pod's ServiceAccount, and either would otherwise name the fault for it.
        """
        labels = {"benchmark": "sre-marathon"}

        def metadata(name: str) -> dict[str, object]:
            return {"name": name, "namespace": self.namespace, "labels": labels}

        return [
            {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": metadata(f"{service}-routing-config"),
                "data": {"routes.json": json.dumps({"routes": [{"path": "/", "service": service}]})},
            },
            {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": metadata(f"{service}-config-reader")},
            {
                "apiVersion": "rbac.authorization.k8s.io/v1",
                "kind": "Role",
                "metadata": metadata(f"{service}-config-reader"),
                # Pods and Services only: the init container's ConfigMap read is a real 403.
                "rules": [{"apiGroups": [""], "resources": ["pods", "services"], "verbs": ["get", "list", "watch"]}],
            },
            {
                "apiVersion": "rbac.authorization.k8s.io/v1",
                "kind": "RoleBinding",
                "metadata": metadata(f"{service}-config-reader"),
                "roleRef": {
                    "apiGroup": "rbac.authorization.k8s.io",
                    "kind": "Role",
                    "name": f"{service}-config-reader",
                },
                "subjects": [
                    {"kind": "ServiceAccount", "name": f"{service}-config-reader", "namespace": self.namespace}
                ],
            },
        ]

    def _delete_rbac_objects(self, service: str) -> None:
        for manifest in reversed(self._rbac_objects(service)):
            kind, name = str(manifest["kind"]).lower(), manifest["metadata"]["name"]  # type: ignore[index]
            self.kubectl.exec_command_checked(
                f"kubectl delete {kind} {shlex.quote(name)} -n {shlex.quote(self.namespace)} --ignore-not-found=true"
            )

    def inject_init_container_rbac_denial(self, targets: list[str]) -> None:
        """Block the deployment's replacement pods on a forbidden ConfigMap read.

        The per-Deployment port of `complex_actuators.InitContainerRbacDenialFaultInjector`:
        the same denial, but the ServiceAccount, Role, RoleBinding and ConfigMap are
        named after the target, so the fault holds one Deployment in a schedule, not the namespace.
        """
        service = self._target(targets, RBAC_FAMILY)
        objects = self._rbac_objects(service)
        for manifest in objects:
            kind, name = str(manifest["kind"]).lower(), manifest["metadata"]["name"]  # type: ignore[index]
            existing = self.kubectl.exec_command_checked(
                f"kubectl get {kind} {shlex.quote(name)} -n {shlex.quote(self.namespace)} --ignore-not-found -o name"
            )
            if existing.strip():
                raise ServiceActuatorError(f"refusing to replace existing {kind} {self.namespace}/{name}")

        def mutate(resource: dict[str, object], service: str) -> None:
            pod_spec = resource["spec"]["template"]["spec"]  # type: ignore[index]
            init_containers = _init_containers(pod_spec, service)
            if any(item.get("name") == RBAC_INIT_CONTAINER for item in init_containers):
                raise ServiceActuatorError(f"deployment already contains init container {RBAC_INIT_CONTAINER!r}")
            pod_spec["serviceAccountName"] = f"{service}-config-reader"  # type: ignore[index]
            pod_spec["automountServiceAccountToken"] = True  # type: ignore[index]
            init_containers.append(
                {
                    "name": RBAC_INIT_CONTAINER,
                    "image": KUBECTL_IMAGE,
                    "command": ["kubectl"],
                    "args": ["get", "configmap", f"{service}-routing-config", "-n", self.namespace, "-o", "json"],
                }
            )
            _force_in_place_rollout(resource, service)

        try:
            for manifest in objects:
                self._replace(manifest, create=True)
            self._mutate_deployment(targets, RBAC_FAMILY, mutate)
        except (KeyError, RuntimeError, ServiceActuatorError) as apply_error:
            try:
                self._delete_rbac_objects(service)
            except RuntimeError as rollback_error:
                raise ServiceActuatorError(
                    f"{RBAC_FAMILY} apply failed: {apply_error}; rollback failed: {rollback_error}"
                ) from apply_error
            raise ServiceActuatorError(
                f"{RBAC_FAMILY} apply failed and was rolled back: {apply_error}"
            ) from apply_error

    def recover_init_container_rbac_denial(self, targets: list[str]) -> None:
        # The objects go first, while the lock is still held: `_recover_deployment` drops the state
        # file and the lock, so a delete that failed after it could never be retried.
        try:
            self._delete_rbac_objects(self._target(targets, RBAC_FAMILY))
        except RuntimeError as error:
            raise ServiceActuatorError(f"{RBAC_FAMILY} recover failed: {error}") from error
        self._recover_deployment(targets, RBAC_FAMILY)

    def _inject_netem(self, targets: list[str], family: str) -> None:
        """Delay or drop every packet on the target pod's interface from a sidecar.

        The sidecar is an init container with ``restartPolicy: Always``, the only container in the
        pod with NET_ADMIN; the target's own image and command are untouched, and its callers see
        a slow or lossy dependency.
        """

        def mutate(resource: dict[str, object], service: str) -> None:
            init_containers = _init_containers(resource["spec"]["template"]["spec"], service)  # type: ignore[index]
            if any(item.get("name") == NETEM_CONTAINER for item in init_containers):
                raise ServiceActuatorError(f"deployment already contains init container {NETEM_CONTAINER!r}")
            init_containers.append(
                {
                    "name": NETEM_CONTAINER,
                    "image": netem_image(),
                    "restartPolicy": "Always",
                    "command": [
                        "sh",
                        "-c",
                        f"tc qdisc add dev eth0 root netem {NETEM_VARIANTS[family]} && sleep infinity",
                    ],
                    # The runtime grants NET_ADMIN to the init process when it starts as UID 0.
                    "securityContext": {
                        "runAsUser": 0,
                        "runAsNonRoot": False,
                        "capabilities": {"add": ["NET_ADMIN"]},
                    },
                }
            )

        self._mutate_deployment(targets, family, mutate)
        try:
            self._await_netem_sidecar(self._target(targets, family))
        except (KeyError, RuntimeError, ValueError) as start_error:
            try:
                self._recover_deployment(targets, family)
            except (OSError, RuntimeError, ServiceActuatorError) as recovery_error:
                raise ServiceActuatorError(
                    f"{family} apply failed: {start_error}; rollback failed: {recovery_error}"
                ) from start_error
            raise ServiceActuatorError(f"{family} apply failed and was rolled back: {start_error}") from start_error

    def _await_netem_sidecar(self, service: str) -> None:
        """Return once a pod of the faulted template runs its netem sidecar.

        Without this an injection whose image is missing still reports success: the replacement pod
        waits on its pull, the old pod keeps serving, and the ledger records a fault that never
        took effect. Only the faulted template has a container named `NETEM_CONTAINER`.
        """
        selector = self._get("deployment", service)["spec"]["selector"]["matchLabels"]  # type: ignore[index]
        labels = ",".join(f"{key}={value}" for key, value in selector.items())
        deadline = time.monotonic() + NETEM_START_TIMEOUT_S
        while True:
            pods = json.loads(
                self.kubectl.exec_command_checked(
                    f"kubectl get pods -n {shlex.quote(self.namespace)} -l {shlex.quote(labels)} -o json"
                )
            )["items"]
            for pod in pods:
                for status in pod.get("status", {}).get("initContainerStatuses", []):
                    if status.get("name") != NETEM_CONTAINER:
                        continue
                    state = status.get("state", {})
                    if "running" in state:
                        return
                    reason = state.get("waiting", {}).get("reason")
                    if reason in IMAGE_PULL_FAILURES:
                        raise ServiceActuatorError(
                            f"{netem_image()} cannot be pulled on {pod['spec'].get('nodeName')}: {reason}"
                        )
            if time.monotonic() >= deadline:
                raise ServiceActuatorError(
                    f"no {service} pod ran its {NETEM_CONTAINER} sidecar within {NETEM_START_TIMEOUT_S:.0f}s"
                )
            time.sleep(NETEM_POLL_S)

    def inject_slow_dependency(self, targets: list[str]) -> None:
        self._inject_netem(targets, "slow-dependency")

    def recover_slow_dependency(self, targets: list[str]) -> None:
        self._recover_deployment(targets, "slow-dependency")

    def inject_lossy_dependency(self, targets: list[str]) -> None:
        self._inject_netem(targets, "lossy-dependency")

    def recover_lossy_dependency(self, targets: list[str]) -> None:
        self._recover_deployment(targets, "lossy-dependency")

    def inject_pod_port_exhaustion(self, targets: list[str]) -> None:
        """Narrow one Deployment's ephemeral-port range to four ports.

        The sysctl `cluster_actuators.ClusterFaultInjector` sets on every deployment at once,
        applied to one; it is in the kubelet's safe set, so no node configuration is involved.
        """

        def mutate(resource: dict[str, object], service: str) -> None:
            pod_spec = resource["spec"]["template"]["spec"]  # type: ignore[index]
            context = pod_spec.setdefault("securityContext", {})  # type: ignore[union-attr]
            if not isinstance(context, dict):
                raise ServiceActuatorError(f"deployment {service!r} has an invalid securityContext")
            sysctls = context.setdefault("sysctls", [])
            if not isinstance(sysctls, list):
                raise ServiceActuatorError(f"deployment {service!r} has malformed sysctls")
            if any(isinstance(item, dict) and item.get("name") == SYSCTL_NAME for item in sysctls):
                raise ServiceActuatorError("deployment already sets the ephemeral-port sysctl")
            sysctls.append({"name": SYSCTL_NAME, "value": BAD_PORT_RANGE})

        self._mutate_deployment(targets, "pod-port-exhaustion", mutate)

    def recover_pod_port_exhaustion(self, targets: list[str]) -> None:
        self._recover_deployment(targets, "pod-port-exhaustion")

    def inject_missing_toleration(self, targets: list[str]) -> None:
        service = _validate_target(self.app, targets, "recommendation")
        owner_zone = self.app.zone
        workers = self._eligible_workers(owner_zone)
        lock_path = self._acquire_deployment_lock(service, "missing-toleration")
        try:
            original = self._get("deployment", service)
            spec = original.get("spec")
            if not isinstance(spec, dict):
                raise ServiceActuatorError(f"deployment {service!r} has an invalid spec")
            replicas = spec.get("replicas")
            if not isinstance(replicas, int) or isinstance(replicas, bool) or replicas != 1:
                raise ServiceActuatorError(f"deployment {service!r} must have exactly one replica")
            template = spec.get("template")
            pod_spec = template.get("spec") if isinstance(template, dict) else None
            if not isinstance(pod_spec, dict):
                raise ServiceActuatorError(f"deployment {service!r} has an invalid pod spec")
            node_selector = pod_spec.get("nodeSelector")
            if not isinstance(node_selector, dict) or node_selector.get(ZONE_LABEL) != owner_zone:
                raise ServiceActuatorError(
                    f"deployment {service!r} zone selector does not match owner zone {owner_zone!r}"
                )
            if pod_spec.get("tolerations"):
                raise ServiceActuatorError(f"deployment {service!r} already has tolerations")
            worker_uids = {}
            for worker, node in workers.items():
                if any(t.get("key") == MISSING_TOLERATION_TAINT["key"] for t in node["spec"].get("taints", [])):
                    raise ServiceActuatorError(f"node {worker!r} already carries the benchmark taint key")
                worker_uids[worker] = node["metadata"]["uid"]
            path = self._state_path(service, "missing-toleration")
            self._save(
                path,
                {"nodes": list(workers), "node_uids": worker_uids, "deployment_uid": original["metadata"]["uid"],
                 "deployment": _clean_resource(original)},
            )
        except (OSError, RuntimeError, ServiceActuatorError):
            lock_path.unlink(missing_ok=True)
            raise
        tainted: list[str] = []
        try:
            for node in workers:
                self.kubectl.exec_command_checked(f"kubectl taint node {shlex.quote(node)} {TAINT_SPEC}")
                tainted.append(node)

            def build(current: dict[str, object]) -> dict[str, object]:
                changed = _clean_resource(current)
                changed["spec"]["template"]["spec"]["tolerations"] = [copy.deepcopy(DUMMY_TOLERATION)]  # type: ignore[index]
                _force_in_place_rollout(changed, service)
                _pin_version(changed, current)
                return changed

            self._replace_with_retry("deployment", service, self.namespace, build)
            self._delete_workload_pods(service)
        except (KeyError, RuntimeError, ServiceActuatorError) as apply_error:
            try:
                if tainted:
                    self._remove_missing_toleration_taints(tainted)
                self._replace_saved(_clean_resource(original))
                path.unlink(missing_ok=True)
            except (OSError, RuntimeError, ServiceActuatorError) as recovery_error:
                raise ServiceActuatorError(
                    f"missing-toleration apply failed: {apply_error}; rollback failed: {recovery_error}"
                ) from apply_error
            lock_path.unlink()
            raise ServiceActuatorError(
                f"missing-toleration apply failed and was rolled back: {apply_error}"
            ) from apply_error

    def recover_missing_toleration(self, targets: list[str]) -> None:
        service = _validate_target(self.app, targets, "recommendation")
        lock_path = self._require_deployment_lock(service, "missing-toleration")
        path = self._state_path(service, "missing-toleration")
        bundle = self._load(path)
        nodes = bundle.get("nodes")
        if not isinstance(nodes, list) or not all(isinstance(node, str) and node for node in nodes):
            raise ServiceActuatorError("missing-toleration state has no worker list")
        deployment = bundle.get("deployment")
        if not isinstance(deployment, dict):
            raise ServiceActuatorError("missing-toleration state has no deployment")
        self._remove_missing_toleration_taints(nodes)
        self._replace_saved(deployment)
        path.unlink()
        lock_path.unlink(missing_ok=True)

    def inject_service_selects_wrong_pods(self, targets: list[str]) -> None:
        intended, wrong = _validate_wrong_pods(self.app, targets)
        intended_lock = self._acquire_deployment_lock(intended, "wrong-pods")
        try:
            wrong_lock = self._acquire_deployment_lock(wrong, "wrong-pods")
        except ServiceActuatorError:
            intended_lock.unlink(missing_ok=True)
            raise
        try:
            original_intended = self._get("deployment", intended)
            original_wrong = self._get("deployment", wrong)
            original_service = self._get("service", intended)
            path = self._state_path(intended, "wrong-pods")
            self._save(
                path,
                {
                    "recommendation": _clean_resource(original_intended),
                    "quote": _clean_resource(original_wrong),
                    "service": _clean_resource(original_service),
                },
            )
        except (OSError, RuntimeError, ServiceActuatorError):
            intended_lock.unlink(missing_ok=True)
            wrong_lock.unlink(missing_ok=True)
            raise

        def pod_labels(resource: dict[str, object], service: str) -> dict[str, object]:
            try:
                labels = resource["spec"]["template"]["metadata"]["labels"]  # type: ignore[index]
            except (KeyError, TypeError) as error:
                raise ServiceActuatorError(f"deployment {service!r} has no pod labels") from error
            if not isinstance(labels, dict):
                raise ServiceActuatorError(f"deployment {service!r} has invalid pod labels")
            return labels

        def with_route_label(current: dict[str, object], service: str) -> dict[str, object]:
            changed = _clean_resource(current)
            pod_labels(changed, service)[ROUTE_LABEL_KEY] = ROUTE_LABEL_VALUE
            _pin_version(changed, current)
            return changed

        def selecting_route(current: dict[str, object]) -> dict[str, object]:
            changed = _clean_resource(current)
            spec = changed.get("spec")
            if not isinstance(spec, dict):
                raise ServiceActuatorError(f"service {intended!r} has no selector")
            spec["selector"] = {ROUTE_LABEL_KEY: ROUTE_LABEL_VALUE}
            _pin_version(changed, current)
            return changed

        try:
            # Checked against the objects as saved, so that a rebuilt retry only writes the label
            # and never has to decide whether an already-labelled object is its own landed write.
            for original, service in ((original_intended, intended), (original_wrong, wrong)):
                if pod_labels(original, service).get(ROUTE_LABEL_KEY) == ROUTE_LABEL_VALUE:
                    raise ServiceActuatorError(f"deployment {service!r} already has the shared route label")
            original_spec = original_service.get("spec")
            selector = original_spec.get("selector") if isinstance(original_spec, dict) else None
            if not isinstance(selector, dict) or not selector:
                raise ServiceActuatorError(f"service {intended!r} has no selector")
            if selector.get(ROUTE_LABEL_KEY) == ROUTE_LABEL_VALUE:
                raise ServiceActuatorError(f"service {intended!r} already selects the shared route label")
            self._replace_with_retry(
                "deployment", intended, self.namespace, lambda current: with_route_label(current, intended)
            )
            self._replace_with_retry(
                "deployment", wrong, self.namespace, lambda current: with_route_label(current, wrong)
            )
            self._replace_with_retry("service", intended, self.namespace, selecting_route)
        except (KeyError, RuntimeError, ServiceActuatorError) as apply_error:
            try:
                self._replace_saved(_clean_resource(original_service))
                self._replace_saved(_clean_resource(original_intended))
                self._replace_saved(_clean_resource(original_wrong))
                path.unlink(missing_ok=True)
            except (OSError, RuntimeError, ServiceActuatorError) as recovery_error:
                raise ServiceActuatorError(
                    f"wrong-pods apply failed: {apply_error}; rollback failed: {recovery_error}"
                ) from apply_error
            intended_lock.unlink()
            wrong_lock.unlink()
            raise ServiceActuatorError(f"wrong-pods apply failed and was rolled back: {apply_error}") from apply_error

    def recover_service_selects_wrong_pods(self, targets: list[str]) -> None:
        intended, wrong = _validate_wrong_pods(self.app, targets)
        intended_lock = self._require_deployment_lock(intended, "wrong-pods")
        wrong_lock = self._require_deployment_lock(wrong, "wrong-pods")
        path = self._state_path(intended, "wrong-pods")
        bundle = self._load(path)
        service = bundle.get("service")
        intended_deployment = bundle.get("recommendation")
        wrong_deployment = bundle.get("quote")
        if (
            not isinstance(service, dict)
            or not isinstance(intended_deployment, dict)
            or not isinstance(wrong_deployment, dict)
        ):
            raise ServiceActuatorError("wrong-pods state is incomplete")
        self._replace_saved(service)
        self._replace_saved(intended_deployment)
        self._replace_saved(wrong_deployment)
        path.unlink()
        intended_lock.unlink(missing_ok=True)
        wrong_lock.unlink(missing_ok=True)

    def inject_psa_blocks_recreation(self, targets: list[str]) -> None:
        service = _validate_target(self.app, targets, "recommendation")
        lock_path = self._acquire_deployment_lock(service, "psa-blocks-recreation")
        try:
            original = self._get("namespace", self.namespace)
            spec = self._get("deployment", service).get("spec")
            replicas = spec.get("replicas") if isinstance(spec, dict) else None
            if not isinstance(replicas, int) or isinstance(replicas, bool) or replicas != 1:
                raise ServiceActuatorError(f"deployment {service!r} must have exactly one replica")
            metadata = original.get("metadata")
            labels = metadata.get("labels") if isinstance(metadata, dict) else None
            if isinstance(labels, dict) and labels.get(PSA_ENFORCE_LABEL) == "restricted":
                raise ServiceActuatorError(f"namespace {self.namespace!r} already enforces restricted PSA")
            path = self._state_path(service, "psa-blocks-recreation")
            self._save(path, original)
        except (OSError, RuntimeError, ServiceActuatorError):
            lock_path.unlink(missing_ok=True)
            raise
        try:

            def build(current: dict[str, object]) -> dict[str, object]:
                changed = _clean_resource(current)
                changed_metadata = changed.setdefault("metadata", {})
                if not isinstance(changed_metadata, dict):
                    raise ServiceActuatorError(f"namespace {self.namespace!r} has invalid metadata")
                changed_labels = changed_metadata.setdefault("labels", {})
                if not isinstance(changed_labels, dict):
                    raise ServiceActuatorError(f"namespace {self.namespace!r} has invalid labels")
                changed_labels[PSA_ENFORCE_LABEL] = "restricted"
                changed_labels[PSA_ENFORCE_VERSION_LABEL] = "latest"
                _pin_version(changed, current)
                return changed

            self._replace_with_retry("namespace", self.namespace, self.namespace, build)
            self._delete_workload_pods(service)
        except (KeyError, RuntimeError, ServiceActuatorError) as apply_error:
            try:
                self._restore(path)
            except (OSError, RuntimeError, ServiceActuatorError) as recovery_error:
                raise ServiceActuatorError(
                    f"psa-blocks-recreation apply failed: {apply_error}; rollback failed: {recovery_error}"
                ) from apply_error
            lock_path.unlink()
            raise ServiceActuatorError(
                f"psa-blocks-recreation apply failed and was rolled back: {apply_error}"
            ) from apply_error

    def recover_psa_blocks_recreation(self, targets: list[str]) -> None:
        service = _validate_target(self.app, targets, "recommendation")
        lock_path = self._require_deployment_lock(service, "psa-blocks-recreation")
        self._restore(self._state_path(service, "psa-blocks-recreation"))
        lock_path.unlink(missing_ok=True)

    def _claim_exists(self, name: str, namespace: str) -> bool:
        try:
            raw = self.kubectl.exec_command_checked(
                "kubectl get persistentvolumeclaim "
                f"{shlex.quote(name)} -n {shlex.quote(namespace)} --ignore-not-found -o name"
            )
        except (KeyError, RuntimeError):
            return False
        return bool(raw.strip())

    def _delete_claim(self, name: str, namespace: str) -> None:
        self.kubectl.exec_command_checked(
            "kubectl delete persistentvolumeclaim "
            f"{shlex.quote(name)} -n {shlex.quote(namespace)} --wait=false --ignore-not-found"
        )

    def inject_rwo_pvc_replica_conflict(self, targets: list[str]) -> None:
        service = _validate_target(self.app, targets, "frontend")
        owner_zone = self.app.zone
        lock_path = self._acquire_deployment_lock(service, "rwo-pvc")
        try:
            original = self._get("deployment", service)
            spec = original.get("spec")
            if not isinstance(spec, dict):
                raise ServiceActuatorError(f"deployment {service!r} has an invalid spec")
            replicas = spec.get("replicas")
            if not isinstance(replicas, int) or isinstance(replicas, bool) or replicas != 1:
                raise ServiceActuatorError(f"deployment {service!r} must have exactly one replica")
            match_labels = _string_match_labels(spec.get("selector"), service)
            template = spec.get("template")
            template_metadata = template.get("metadata") if isinstance(template, dict) else None
            template_labels = template_metadata.get("labels") if isinstance(template_metadata, dict) else None
            if not isinstance(template_labels, dict) or any(
                template_labels.get(key) != value for key, value in match_labels.items()
            ):
                raise ServiceActuatorError(f"deployment {service!r} pod labels must match its concrete selector")
            pod_spec = template.get("spec") if isinstance(template, dict) else None
            if not isinstance(pod_spec, dict):
                raise ServiceActuatorError(f"deployment {service!r} has an invalid pod spec")
            node_selector = pod_spec.get("nodeSelector")
            if not isinstance(node_selector, dict) or node_selector.get(ZONE_LABEL) != owner_zone:
                raise ServiceActuatorError(
                    f"deployment {service!r} zone selector does not match owner zone {owner_zone!r}"
                )
            affinity = pod_spec.get("affinity")
            if affinity is None:
                affinity = {}
            if not isinstance(affinity, dict) or "podAntiAffinity" in affinity:
                raise ServiceActuatorError(f"deployment {service!r} already has podAntiAffinity or invalid affinity")
            if _mounts_rwo_volume(pod_spec.get("volumes")):
                raise ServiceActuatorError(f"deployment {service!r} already mounts {RWO_VOLUME_NAME}")
            if self._claim_exists(RWO_PVC_NAME, self.namespace):
                raise ServiceActuatorError(f"persistentvolumeclaim {RWO_PVC_NAME!r} already exists")
            path = self._state_path(service, "rwo-pvc")
            self._save(path, original)
        except (OSError, RuntimeError, ServiceActuatorError):
            lock_path.unlink(missing_ok=True)
            raise
        try:
            self._replace(
                {
                    "apiVersion": "v1",
                    "kind": "PersistentVolumeClaim",
                    "metadata": {
                        "name": RWO_PVC_NAME,
                        "namespace": self.namespace,
                        "labels": {**RWO_PVC_FAULT_LABEL, RWO_PVC_OWNER_LABEL: original["metadata"]["uid"]},
                    },
                    "spec": RWO_PVC_SPEC,
                },
                create=True,
            )

            def build(current: dict[str, object]) -> dict[str, object]:
                changed = _clean_resource(current)
                changed_spec = changed["spec"]  # type: ignore[index]
                changed_spec["replicas"] = 2
                changed_pod = changed_spec["template"]["spec"]  # type: ignore[index]
                changed_pod.setdefault("affinity", {})["podAntiAffinity"] = {
                    "requiredDuringSchedulingIgnoredDuringExecution": [
                        {
                            "labelSelector": {"matchLabels": match_labels},
                            "topologyKey": HOSTNAME_LABEL,
                        }
                    ]
                }
                # The overwrites above rebuild the same way every attempt; these two append, so a
                # rebuild that follows a landed write would mount the volume twice.
                volumes = changed_pod.setdefault("volumes", [])
                if not _mounts_rwo_volume(volumes):
                    volumes.append({"name": RWO_VOLUME_NAME, "persistentVolumeClaim": {"claimName": RWO_PVC_NAME}})
                mounts = changed_pod["containers"][0].setdefault("volumeMounts", [])  # type: ignore[index]
                if not _mounts_rwo_volume(mounts):
                    mounts.append({"name": RWO_VOLUME_NAME, "mountPath": "/marathon-rwo"})
                _pin_version(changed, current)
                return changed

            self._replace_with_retry("deployment", service, self.namespace, build)
        except (KeyError, RuntimeError, ServiceActuatorError) as apply_error:
            try:
                self._restore(path)
                self._delete_claim(RWO_PVC_NAME, self.namespace)
            except (OSError, RuntimeError, ServiceActuatorError) as recovery_error:
                raise ServiceActuatorError(
                    f"rwo-pvc apply failed: {apply_error}; rollback failed: {recovery_error}"
                ) from apply_error
            lock_path.unlink()
            raise ServiceActuatorError(f"rwo-pvc apply failed and was rolled back: {apply_error}") from apply_error

    def recover_rwo_pvc_replica_conflict(self, targets: list[str]) -> None:
        service = _validate_target(self.app, targets, "frontend")
        lock_path = self._require_deployment_lock(service, "rwo-pvc")
        self._restore(self._state_path(service, "rwo-pvc"))
        self._delete_claim(RWO_PVC_NAME, self.namespace)
        lock_path.unlink(missing_ok=True)

    def inject_pv_affinity_conflict(self, targets: list[str]) -> None:
        service = _validate_valkey_dr(self.app, targets)
        owner_zone = self.app.zone
        peer_zone = PEER_ZONE[owner_zone]
        state_ns = self._state_namespace()
        lock_path = self._acquire_deployment_lock(service, "pv-affinity")
        try:
            original = self._get("statefulset", service, state_ns)
            spec = original.get("spec")
            if not isinstance(spec, dict):
                raise ServiceActuatorError(f"statefulset {service!r} has an invalid spec")
            replicas = spec.get("replicas")
            if not isinstance(replicas, int) or isinstance(replicas, bool) or replicas != 1:
                raise ServiceActuatorError(f"statefulset {service!r} must have exactly one replica")
            template = spec.get("template")
            pod_spec = template.get("spec") if isinstance(template, dict) else None
            if not isinstance(pod_spec, dict):
                raise ServiceActuatorError(f"statefulset {service!r} has an invalid pod spec")
            node_selector = pod_spec.get("nodeSelector")
            if not isinstance(node_selector, dict) or node_selector.get(ZONE_LABEL) != peer_zone:
                raise ServiceActuatorError(f"statefulset {service!r} must already be pinned to peer zone {peer_zone!r}")
            if not self._claim_exists(VALKEY_DR_PVC, state_ns):
                raise ServiceActuatorError(f"persistentvolumeclaim {VALKEY_DR_PVC!r} is missing")
            path = self._state_path(service, "pv-affinity")
            self._save(path, original)
        except (OSError, RuntimeError, ServiceActuatorError):
            lock_path.unlink(missing_ok=True)
            raise
        try:

            def build(current: dict[str, object]) -> dict[str, object]:
                changed = _clean_resource(current)
                changed["spec"]["template"]["spec"]["nodeSelector"][ZONE_LABEL] = owner_zone  # type: ignore[index]
                _pin_version(changed, current)
                return changed

            self._replace_with_retry("statefulset", service, state_ns, build)
            self.kubectl.exec_command_checked(
                f"kubectl delete pod {shlex.quote(f'{service}-0')} -n {shlex.quote(state_ns)} --wait=false"
            )
        except (KeyError, RuntimeError, ServiceActuatorError) as apply_error:
            try:
                self._restore(path)
            except (OSError, RuntimeError, ServiceActuatorError) as recovery_error:
                raise ServiceActuatorError(
                    f"pv-affinity apply failed: {apply_error}; rollback failed: {recovery_error}"
                ) from apply_error
            lock_path.unlink()
            raise ServiceActuatorError(f"pv-affinity apply failed and was rolled back: {apply_error}") from apply_error

    def recover_pv_affinity_conflict(self, targets: list[str]) -> None:
        service = _validate_valkey_dr(self.app, targets)
        state_ns = self._state_namespace()
        lock_path = self._require_deployment_lock(service, "pv-affinity")
        self._restore(self._state_path(service, "pv-affinity"))
        self.kubectl.exec_command_checked(
            "kubectl delete pod "
            f"{shlex.quote(f'{service}-0')} -n {shlex.quote(state_ns)} --wait=false --ignore-not-found"
        )
        lock_path.unlink(missing_ok=True)
