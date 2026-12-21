"""Director-compatible actuators for compound Astronomy Shop faults."""

from __future__ import annotations

import json
import logging
import os
import shlex
import tempfile
import textwrap
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path

import yaml
from sregym.generators.fault.inject_otel import OtelFaultInjector
from sregym.service.kubectl import KubeCtl

from faults.kube_conflict import retry_mutating_write, retry_write
from faults.service_actuators import KUBECTL_IMAGE

logger = logging.getLogger("marathon.faults.complex")

APP_TO_STATE_NAMESPACE = {
    "astronomy-shop-a": "astronomy-state-a",
    "astronomy-shop-b": "astronomy-state-b",
}
APP_TO_OWNER_ZONE = {
    "astronomy-shop-a": "z-a",
    "astronomy-shop-b": "z-b",
}
HIGH_CPU_FLAGS = {
    "ad": "adHighCpu",
    "cart": "cartHighCpu",
    "checkout": "checkoutHighCpu",
    "currency": "currencyHighCpu",
    "email": "emailHighCpu",
    "frontend": "frontendHighCpu",
    "frontend-proxy": "frontendProxyHighCpu",
    "image-provider": "imageProviderHighCpu",
    "llm": "llmHighCpu",
    "payment": "paymentHighCpu",
    "product-catalog": "productCatalogHighCpu",
    "product-reviews": "productReviewsHighCpu",
    "quote": "quoteHighCpu",
    "recommendation": "recommendationHighCpu",
    "shipping": "shippingHighCpu",
}
STATE_DIR = Path(os.environ.get("MARATHON_FAULT_STATE_DIR", "/tmp/sre-marathon/fault-state"))
VALKEY_PASSWORD = "mirage-smoke"
VALKEY_IMAGE = "valkey/valkey:9.0.1-alpine3.23"
VALKEY_FLOOD_JOB = "marathon-valkey-memory-flood"
VALKEY_CLEANUP_JOB = "marathon-valkey-memory-cleanup"
VALKEY_FLOOD_PREFIX = "marathon:memory-flood:"
VALKEY_FLOOD_KEY_COUNT = 256
TRAFFIC_OVERLOAD_FLAG = "loadGeneratorFloodHomepage"
TRAFFIC_OVERLOAD_STATE = "traffic-overload.json"
SITE_LISTENERS = {
    "astronomy-shop-a": 8081,
    "astronomy-shop-b": 8082,
}
ROUTING_NAMESPACE = "mirage-routing"
LOAD_GENERATOR = "load-generator"
EDGE_WAF_SERVICE = "frontend-proxy"
EDGE_WAF_JOB = "marathon-edge-waf-traffic"

DELETE_ATTEMPTS = 3
"""Attempts for a Job deletion, deliberately far below `kube_conflict.ATTEMPTS`.

The deletes below carry `--wait=true --timeout=300s`, so an attempt is not the sub-second round
trip the write path retries — it can burn five minutes on its own. `_revert` is called inside the
continuous runner's tick loop (`harness/continuous.py`), not only at teardown, so ten attempts
would be up to fifty minutes of a tick spent waiting on a Job that is already gone. Three bounds
the worst case while still covering the failure these retries exist for: a single lost
acknowledgment. `--ignore-not-found=true` is what makes the retry safe — a delete that landed and
lost its answer exits 0 on the next attempt rather than failing.
"""
EDGE_WAF_FAMILY = "edge-waf-regex-saturation"
EDGE_WAF_REGEX = "^([a-zA-Z]+)*$"
FD_EXHAUSTION_FAMILY = "file-descriptor-exhaustion"
FD_EXHAUSTION_JOB = "marathon-fd-flood"
FD_EXHAUSTION_LIMIT = 1024
FD_EXHAUSTION_CONNECTIONS = 1100
RBAC_SERVICE = "frontend"
RBAC_FAMILY = "init-container-rbac-denial"
RBAC_CONFIGMAP = "app-routing-config"
RBAC_SERVICE_ACCOUNT = "frontend-rbac-sa"
RBAC_ROLE = "frontend-rbac-denial"
RBAC_ROLE_BINDING = "frontend-rbac-denial"
RBAC_RESOURCES = (
    ("configmap", RBAC_CONFIGMAP),
    ("serviceaccount", RBAC_SERVICE_ACCOUNT),
    ("role", RBAC_ROLE),
    ("rolebinding", RBAC_ROLE_BINDING),
)
IN_PLACE_ROLLING_UPDATE = {
    "type": "RollingUpdate",
    "rollingUpdate": {"maxUnavailable": 1, "maxSurge": 0},
}
INTERNAL_TRAFFIC_POLICY_FAMILY = "internal-traffic-policy-local"
INTERNAL_TRAFFIC_POLICY_CALLER = "frontend"
INTERNAL_TRAFFIC_POLICY_CALLEE = "recommendation"
ZONE_LABEL = "topology.kubernetes.io/zone"
HOSTNAME_LABEL = "kubernetes.io/hostname"


class ComplexActuatorError(RuntimeError):
    """A compound actuator could not complete or restore all of its changes."""


def _validate(namespace: str, targets: list[str], expected: str) -> None:
    if namespace not in APP_TO_STATE_NAMESPACE:
        raise ValueError(f"unsupported Astronomy Shop namespace {namespace!r}")
    if targets != [expected]:
        raise ValueError(f"expected targets [{expected!r}], got {targets!r}")


def _container(deployment: dict[str, object], name: str) -> dict[str, object]:
    try:
        containers = deployment["spec"]["template"]["spec"]["containers"]  # type: ignore[index]
        return next(container for container in containers if container.get("name") == name)  # type: ignore[union-attr]
    except (KeyError, StopIteration, TypeError) as error:
        raise ComplexActuatorError(f"deployment does not contain container {name!r}") from error


def _clean_resource(resource: dict[str, object]) -> dict[str, object]:
    clean = deepcopy(resource)
    clean.pop("status", None)
    metadata = clean.get("metadata")
    if isinstance(metadata, dict):
        for field in ("creationTimestamp", "generation", "managedFields", "uid"):
            metadata.pop(field, None)
    return clean


def _pin_version(replacement: dict[str, object], current: dict[str, object], kind: str, describe: str) -> None:
    """Carry the live object's version onto the body about to replace it."""
    current_metadata = current.get("metadata")
    metadata = replacement.get("metadata")
    if (
        not isinstance(current_metadata, dict)
        or not current_metadata.get("resourceVersion")
        or not isinstance(metadata, dict)
    ):
        raise ComplexActuatorError(f"current {kind} has no resourceVersion: {describe}")
    metadata["resourceVersion"] = current_metadata["resourceVersion"]


def _patch_command(deployment: str, namespace: str, patch: dict[str, object]) -> str:
    payload = json.dumps(patch, separators=(",", ":"))
    return (
        f"kubectl patch deployment {shlex.quote(deployment)} -n {shlex.quote(namespace)} "
        f"--type=strategic -p {shlex.quote(payload)}"
    )


def _container_index(deployment: dict[str, object], name: str) -> int:
    try:
        containers = deployment["spec"]["template"]["spec"]["containers"]  # type: ignore[index]
        return next(index for index, container in enumerate(containers) if container.get("name") == name)
    except (KeyError, StopIteration, TypeError) as error:
        raise ComplexActuatorError(f"deployment does not contain container {name!r}") from error


def _json_patch_command(deployment: str, namespace: str, ops: list[dict[str, object]]) -> str:
    payload = json.dumps(ops, separators=(",", ":"))
    return (
        f"kubectl patch deployment {shlex.quote(deployment)} -n {shlex.quote(namespace)} "
        f"--type=json -p {shlex.quote(payload)}"
    )


def _failed_readiness_ops(
    container_index: int,
    probe: dict[str, object],
    strategy: dict[str, object],
) -> list[dict[str, object]]:
    return [
        {
            "op": "replace",
            "path": f"/spec/template/spec/containers/{container_index}/readinessProbe",
            "value": probe,
        },
        {"op": "replace", "path": "/spec/strategy", "value": strategy},
    ]


def _get_resource(kubectl: KubeCtl, kind: str, name: str, namespace: str) -> dict[str, object]:
    raw = kubectl.exec_command_checked(f"kubectl get {kind} {name} -n {namespace} -o json")
    try:
        resource = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ComplexActuatorError(f"invalid {kind} JSON for {namespace}/{name}") from error
    if not isinstance(resource, dict):
        raise ComplexActuatorError(f"invalid {kind} JSON for {namespace}/{name}")
    return resource


def _has_identity(
    resource: object,
    kind: str,
    name: str,
    namespace: str,
    *,
    api_version: str | None = None,
) -> bool:
    if not isinstance(resource, dict):
        return False
    metadata = resource.get("metadata")
    return (
        str(resource.get("kind", "")).lower() == kind
        and (api_version is None or resource.get("apiVersion") == api_version)
        and isinstance(metadata, dict)
        and metadata.get("name") == name
        and metadata.get("namespace") == namespace
    )


def _validate_frontend_proxy_deployment(deployment: object, namespace: str) -> None:
    if not _has_identity(
        deployment,
        "deployment",
        EDGE_WAF_SERVICE,
        namespace,
        api_version="apps/v1",
    ):
        raise ComplexActuatorError(f"invalid Deployment identity for {namespace}/{EDGE_WAF_SERVICE}")


def _load_generator_image(kubectl: KubeCtl) -> str:
    deployment = _get_resource(kubectl, "deployment", LOAD_GENERATOR, ROUTING_NAMESPACE)
    container = _container(deployment, LOAD_GENERATOR)
    image = container.get("image")
    if not isinstance(image, str) or not image.strip():
        raise ComplexActuatorError(f"{ROUTING_NAMESPACE}/{LOAD_GENERATOR} has no pinned container image")
    return image


def _replace_frontend_proxy_deployment(
    kubectl: KubeCtl,
    deployment: dict[str, object],
    namespace: str,
) -> None:
    """Put a saved frontend-proxy Deployment back, rebuilding a write that did not stick.

    Recovery re-sends one body — the snapshot `_save` took — so an attempt only ever needs the
    version it is pinned to re-read. That is why `retry_write` is enough here and the mutating
    guard is not: there is no mutation to re-run, so there is no precondition for a second attempt
    to trip over.
    """

    def write() -> None:
        replacement = deepcopy(deployment)
        _validate_frontend_proxy_deployment(replacement, namespace)
        metadata = replacement.get("metadata")
        if not isinstance(metadata, dict):
            raise ComplexActuatorError(f"deployment {EDGE_WAF_SERVICE!r} has invalid metadata")
        current = _get_resource(kubectl, "deployment", EDGE_WAF_SERVICE, namespace)
        _pin_version(replacement, current, "deployment", f"{namespace}/{EDGE_WAF_SERVICE}")
        kubectl.exec_command_checked(
            "kubectl replace -f -",
            input_data=yaml.safe_dump(replacement, sort_keys=False),
        )

    retry_write(write, describe=f"{namespace}/{EDGE_WAF_SERVICE}")


def _mutate_frontend_proxy_deployment(
    kubectl: KubeCtl,
    namespace: str,
    mutate: Callable[[dict[str, object]], dict[str, object]],
) -> None:
    """Apply one mutation to the live frontend-proxy Deployment, however many writes that takes.

    The inject path cannot go through `_replace_frontend_proxy_deployment`. Its body is built from
    a read the caller already did, so re-sending it carries a `resourceVersion` that is stale the
    moment the first attempt loses — every later attempt then loses the same race with certainty.
    Rebuilding the mutation from a fresh read is what makes a retry mean anything, and
    `retry_mutating_write`'s containment guard is what stops a write that *landed* and lost only
    its acknowledgment from being applied twice: the second `build` would hit the mutation's own
    precondition and raise on a fault that is already live on the cluster.
    """

    def read() -> dict[str, object]:
        return _get_resource(kubectl, "deployment", EDGE_WAF_SERVICE, namespace)

    def build(current: dict[str, object]) -> dict[str, object]:
        replacement = mutate(_clean_resource(current))
        _validate_frontend_proxy_deployment(replacement, namespace)
        _pin_version(replacement, current, "deployment", f"{namespace}/{EDGE_WAF_SERVICE}")
        return replacement

    def send(replacement: dict[str, object]) -> None:
        kubectl.exec_command_checked(
            "kubectl replace -f -",
            input_data=yaml.safe_dump(replacement, sort_keys=False),
        )

    retry_mutating_write(read, build, send, describe=f"{namespace}/{EDGE_WAF_SERVICE}")


def _rollout_frontend_proxy(kubectl: KubeCtl, namespace: str) -> None:
    kubectl.exec_command_checked(f"kubectl rollout status deployment/{EDGE_WAF_SERVICE} -n {namespace} --timeout=300s")


def _restore_frontend_proxy(
    kubectl: KubeCtl,
    deployment: dict[str, object],
    namespace: str,
    errors: list[str],
) -> None:
    try:
        _replace_frontend_proxy_deployment(kubectl, deployment, namespace)
    except (KeyError, TypeError, RuntimeError, ComplexActuatorError) as error:
        errors.append(f"{namespace}/{EDGE_WAF_SERVICE} restore failed: {error}")
    try:
        _rollout_frontend_proxy(kubectl, namespace)
    except RuntimeError as error:
        errors.append(f"{namespace}/{EDGE_WAF_SERVICE} rollout failed: {error}")


class TrafficOverloadFaultInjector:
    """Bind the shared load generator to one site's frontend flood flag with exact rollback."""

    def __init__(self, namespace: str) -> None:
        if namespace not in SITE_LISTENERS:
            raise ValueError(f"unsupported Astronomy Shop namespace {namespace!r}")
        self.namespace = namespace
        self.listener = SITE_LISTENERS[namespace]
        self.kubectl = KubeCtl()

    @property
    def state_path(self) -> Path:
        return STATE_DIR / TRAFFIC_OVERLOAD_STATE

    def _get(self, kind: str, name: str, namespace: str) -> dict[str, object]:
        return _get_resource(self.kubectl, kind, name, namespace)

    def _save(self, configmap: dict[str, object], deployment: dict[str, object]) -> None:
        state = {
            "version": 1,
            "namespace": self.namespace,
            "listener": self.listener,
            "configmap": _clean_resource(configmap),
            "deployment": _clean_resource(deployment),
        }
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self.state_path.open("x", encoding="utf-8") as stream:
                json.dump(state, stream, separators=(",", ":"))
        except FileExistsError as error:
            raise ComplexActuatorError(f"active recovery state already exists: {self.state_path}") from error

    def _load(self) -> dict[str, object]:
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ComplexActuatorError(f"cannot load recovery state {self.state_path}") from error
        expected = {"version", "namespace", "listener", "configmap", "deployment"}
        if (
            not isinstance(state, dict)
            or set(state) != expected
            or state["version"] != 1
            or state["namespace"] != self.namespace
            or state["listener"] != self.listener
            or not isinstance(state["configmap"], dict)
            or not isinstance(state["deployment"], dict)
        ):
            raise ComplexActuatorError(f"invalid recovery state {self.state_path}")
        self._validate_identity(state["configmap"], "configmap", "flagd-config", self.namespace)
        self._validate_identity(state["deployment"], "deployment", LOAD_GENERATOR, ROUTING_NAMESPACE)
        return state

    def _validate_identity(self, resource: object, kind: str, name: str, namespace: str) -> None:
        if not _has_identity(resource, kind, name, namespace):
            raise ComplexActuatorError(f"invalid recovery state {self.state_path}")

    def _replace(self, resource: dict[str, object], kind: str, name: str, namespace: str) -> None:
        """Put a saved resource back, re-reading its version whenever the write loses the race.

        Re-sending one body on every attempt is right here and wrong on the inject path: recovery's
        contract is to restore exactly the snapshot `_save` took, so the body is the point rather
        than a change that has to be re-derived from the object as it now reads.
        """
        self._validate_identity(resource, kind, name, namespace)

        def write() -> None:
            current = self._get(kind, name, namespace)
            replacement = deepcopy(resource)
            _pin_version(replacement, current, kind, f"{namespace}/{name}")
            self.kubectl.exec_command_checked(
                "kubectl replace -f -",
                input_data=yaml.safe_dump(replacement, sort_keys=False),
            )

        retry_write(write, describe=f"{namespace}/{name}")

    def _mutate(
        self,
        mutate: Callable[[dict[str, object]], dict[str, object]],
        kind: str,
        name: str,
        namespace: str,
    ) -> None:
        """Read, change and write in one attempt, so a retry re-derives the change from a fresh read.

        The inject path used to hand `_replace` a body built once, before the retry loop and before
        a 300s flagd rollout wait between the two writes. Re-pinning that body onto a fresh version
        does not lose the race a second time — it wins, discarding whatever moved the object, and
        `mutate`'s own precondition (`"must have an off baseline"`, `"is not in the expected unwired
        baseline"`) then fails on the write that just landed. `retry_mutating_write` recognises that
        landed write and stops instead of reaching the precondition a second time.
        """

        def read() -> dict[str, object]:
            current = self._get(kind, name, namespace)
            self._validate_identity(current, kind, name, namespace)
            return current

        def build(current: dict[str, object]) -> dict[str, object]:
            replacement = mutate(_clean_resource(current))
            _pin_version(replacement, current, kind, f"{namespace}/{name}")
            return replacement

        def send(body: dict[str, object]) -> None:
            self.kubectl.exec_command_checked(
                "kubectl replace -f -",
                input_data=yaml.safe_dump(body, sort_keys=False),
            )

        retry_mutating_write(read, build, send, describe=f"{namespace}/{name}")

    def _restart(self, deployment: str, namespace: str) -> None:
        self.kubectl.exec_command_checked(f"kubectl rollout restart deployment/{deployment} -n {namespace}")
        self.kubectl.exec_command_checked(
            f"kubectl rollout status deployment/{deployment} -n {namespace} --timeout=300s"
        )

    def _flagged_configmap(self, configmap: dict[str, object]) -> dict[str, object]:
        changed = deepcopy(configmap)
        data = changed.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("demo.flagd.json"), str):
            raise ComplexActuatorError("flagd-config must contain string data demo.flagd.json")

        duplicate = False

        def reject_duplicate_flag(pairs: list[tuple[str, object]]) -> dict[str, object]:
            nonlocal duplicate
            if sum(key == TRAFFIC_OVERLOAD_FLAG for key, _ in pairs) > 1:
                duplicate = True
            return dict(pairs)

        try:
            document = json.loads(data["demo.flagd.json"], object_pairs_hook=reject_duplicate_flag)
        except json.JSONDecodeError as error:
            raise ComplexActuatorError("flagd-config demo.flagd.json is invalid JSON") from error
        if duplicate or not isinstance(document, dict):
            raise ComplexActuatorError(f"{TRAFFIC_OVERLOAD_FLAG} must occur exactly once")
        flags = document.get("flags")
        if not isinstance(flags, dict) or list(flags).count(TRAFFIC_OVERLOAD_FLAG) != 1:
            raise ComplexActuatorError(f"{TRAFFIC_OVERLOAD_FLAG} must occur exactly once")
        flag = flags[TRAFFIC_OVERLOAD_FLAG]
        if (
            not isinstance(flag, dict)
            or not isinstance(flag.get("variants"), dict)
            or not {"on", "off"} <= set(flag["variants"])
            or flag.get("defaultVariant") != "off"
        ):
            raise ComplexActuatorError(f"{TRAFFIC_OVERLOAD_FLAG} must have an off baseline and on/off variants")
        flag["defaultVariant"] = "on"
        data["demo.flagd.json"] = json.dumps(document, separators=(",", ":"))
        return changed

    def _wired_deployment(self, deployment: dict[str, object]) -> dict[str, object]:
        changed = deepcopy(deployment)
        container = _container(changed, LOAD_GENERATOR)
        env = container.get("env", [])
        if not isinstance(env, list) or not all(isinstance(item, dict) for item in env):
            raise ComplexActuatorError("load-generator has an invalid environment list")
        names = [item.get("name") for item in env]
        if names.count("LOCUST_HOST") != 1 or "FLAGD_HOST" in names or "FLAGD_OFREP_PORT" in names:
            raise ComplexActuatorError("load-generator is not in the expected unwired baseline")
        values = {
            "FLAGD_HOST": f"flagd.{self.namespace}.svc.cluster.local",
            "FLAGD_OFREP_PORT": "8016",
            "LOCUST_HOST": f"http://mirage-site-router:{self.listener}",
        }
        container["env"] = [item for item in env if item.get("name") not in values]
        container["env"].extend({"name": name, "value": value} for name, value in values.items())
        return changed

    def _restore_component(
        self,
        resource: dict[str, object],
        kind: str,
        name: str,
        namespace: str,
        rollout: str,
        errors: list[str],
    ) -> None:
        try:
            self._replace(resource, kind, name, namespace)
        except (RuntimeError, ComplexActuatorError) as error:
            errors.append(f"{namespace}/{name} restore failed: {error}")
        try:
            self._restart(rollout, namespace)
        except RuntimeError as error:
            errors.append(f"{namespace}/{rollout} rollout failed: {error}")

    def _rollback(self, state: dict[str, object]) -> None:
        errors: list[str] = []
        self._restore_component(
            state["deployment"],  # type: ignore[arg-type]
            "deployment",
            LOAD_GENERATOR,
            ROUTING_NAMESPACE,
            LOAD_GENERATOR,
            errors,
        )
        self._restore_component(
            state["configmap"],  # type: ignore[arg-type]
            "configmap",
            "flagd-config",
            self.namespace,
            "flagd",
            errors,
        )
        if errors:
            raise ComplexActuatorError("; ".join(errors))
        self.state_path.unlink()

    def inject_fault(self, targets: list[str]) -> None:
        _validate(self.namespace, targets, "frontend")
        configmap = _clean_resource(self._get("configmap", "flagd-config", self.namespace))
        deployment = _clean_resource(self._get("deployment", LOAD_GENERATOR, ROUTING_NAMESPACE))
        self._save(configmap, deployment)
        state = self._load()
        try:
            self._mutate(self._flagged_configmap, "configmap", "flagd-config", self.namespace)
            self._restart("flagd", self.namespace)
            self._mutate(self._wired_deployment, "deployment", LOAD_GENERATOR, ROUTING_NAMESPACE)
            self._restart(LOAD_GENERATOR, ROUTING_NAMESPACE)
        except (KeyError, TypeError, ValueError, RuntimeError, ComplexActuatorError) as apply_error:
            try:
                self._rollback(state)
            except (OSError, RuntimeError, ComplexActuatorError) as rollback_error:
                raise ComplexActuatorError(
                    f"traffic overload apply failed: {apply_error}; rollback failed: {rollback_error}"
                ) from apply_error
            raise ComplexActuatorError(
                f"traffic overload apply failed and was rolled back: {apply_error}"
            ) from apply_error

    def recover_fault(self, targets: list[str]) -> None:
        _validate(self.namespace, targets, "frontend")
        self._rollback(self._load())


class EdgeWafRegexSaturationFaultInjector:
    """Run the SREGym edge filter and crafted traffic with exact Deployment rollback."""

    def __init__(self, namespace: str) -> None:
        if namespace not in APP_TO_STATE_NAMESPACE:
            raise ValueError(f"unsupported Astronomy Shop namespace {namespace!r}")
        self.namespace = namespace
        self.kubectl = KubeCtl()

    @property
    def state_path(self) -> Path:
        return STATE_DIR / f"{self.namespace}-{EDGE_WAF_SERVICE}-{EDGE_WAF_FAMILY}.json"

    def _save(self, deployment: dict[str, object]) -> None:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        overlaps = sorted(STATE_DIR.glob(f"{self.namespace}-{EDGE_WAF_SERVICE}-*.json"))
        if overlaps:
            raise ComplexActuatorError(f"active recovery state already exists for {self.namespace}/{EDGE_WAF_SERVICE}")
        state = {
            "version": 1,
            "namespace": self.namespace,
            "job": EDGE_WAF_JOB,
            "deployment": deployment,
        }
        try:
            with self.state_path.open("x", encoding="utf-8") as stream:
                json.dump(state, stream, separators=(",", ":"))
        except FileExistsError as error:
            raise ComplexActuatorError(f"active recovery state already exists: {self.state_path}") from error

    def _load(self) -> dict[str, object]:
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ComplexActuatorError(f"cannot load recovery state {self.state_path}") from error
        if (
            not isinstance(state, dict)
            or set(state) != {"version", "namespace", "job", "deployment"}
            or state["version"] != 1
            or state["namespace"] != self.namespace
            or state["job"] != EDGE_WAF_JOB
        ):
            raise ComplexActuatorError(f"invalid recovery state {self.state_path}")
        try:
            _validate_frontend_proxy_deployment(state["deployment"], self.namespace)
        except ComplexActuatorError as error:
            raise ComplexActuatorError(f"invalid recovery state {self.state_path}") from error
        return state

    def _edge_filter_script(self) -> str:
        return textwrap.dedent(
            f"""
            use IO::Socket::INET;
            use IO::Select;

            my $rule = $ENV{{WAF_RULE_REGEX}} || q{{{EDGE_WAF_REGEX}}};
            my $port = $ENV{{ENVOY_PORT}} || 8080;
            my $upstream_host = $ENV{{FRONTEND_HOST}} || "frontend";
            my $upstream_port = $ENV{{FRONTEND_PORT}} || 8080;
            my $server = IO::Socket::INET->new(
                LocalAddr => "0.0.0.0",
                LocalPort => $port,
                Proto => "tcp",
                Listen => 128,
                ReuseAddr => 1
            ) or die "listen failed: $!";

            print "edge request filter listening on $port\\n";
            while (my $client = $server->accept()) {{
                my $request = <$client> || "";
                my @headers = ($request);
                while (my $line = <$client>) {{
                    push @headers, $line;
                    last if $line =~ /^\\r?\\n$/;
                }}
                my $content_length = 0;
                for my $header (@headers) {{
                    if ($header =~ /^Content-Length:\\s*(\\d+)\\s*$/i) {{
                        $content_length = $1;
                        last;
                    }}
                }}
                my $body = "";
                while (length($body) < $content_length) {{
                    my $chunk = "";
                    my $read_bytes = read($client, $chunk, $content_length - length($body));
                    last if !$read_bytes;
                    $body .= $chunk;
                }}

                my ($candidate) = $request =~ /[?&]waf=([^ &]+)/;
                $candidate ||= "";
                my $start = time();

                if (($ENV{{WAF_RULE_ENABLED}} || "true") ne "false") {{
                    $candidate =~ /$rule/;
                }}

                my $elapsed_s = time() - $start;
                print qq({{"event":"request_filter_eval","rule":"$rule",)
                    . qq("candidateLength":) . length($candidate)
                    . qq(,"elapsedSeconds":$elapsed_s}}\\n);

                if ($candidate ne "") {{
                    print $client "HTTP/1.1 200 OK\\r\\nContent-Type: text/plain\\r\\n"
                        . "Connection: close\\r\\nContent-Length: 3\\r\\n\\r\\nok\\n";
                    close $client;
                    next;
                }}

                my $upstream = IO::Socket::INET->new(
                    PeerHost => $upstream_host,
                    PeerPort => $upstream_port,
                    Proto => "tcp",
                    Timeout => 5
                );

                if (!$upstream) {{
                    print $client "HTTP/1.1 502 Bad Gateway\\r\\nContent-Type: text/plain\\r\\n"
                        . "Connection: close\\r\\nContent-Length: 12\\r\\n\\r\\nbad gateway\\n";
                    close $client;
                    next;
                }}

                my $raw_request = join("", @headers);
                $raw_request .= $body;
                $raw_request =~ s/\\r?\\nConnection:.*?\\r?\\n/\\r\\n/ig;
                $raw_request =~ s/\\r?\\nHost:.*?\\r?\\n/\\r\\n/ig;
                my $upstream_headers = "\\r\\nHost: "
                    . $upstream_host . ":" . $upstream_port
                    . "\\r\\nConnection: close\\r\\n\\r\\n";
                $raw_request =~ s/\\r?\\n\\r?\\n$/$upstream_headers/;

                print $upstream $raw_request;
                my $selector = IO::Select->new($upstream);
                my $buffer;
                while ($selector->can_read(1)) {{
                    my $read_bytes = read($upstream, $buffer, 8192);
                    last if !$read_bytes;
                    print $client $buffer;
                }}
                close $upstream;
                close $client;
            }}
            """
        ).strip()

    def _mutated_deployment(self, original: dict[str, object]) -> dict[str, object]:
        changed = deepcopy(original)
        _validate_frontend_proxy_deployment(changed, self.namespace)
        metadata = changed["metadata"]
        if not isinstance(metadata, dict):
            raise ComplexActuatorError(f"deployment {EDGE_WAF_SERVICE!r} has invalid metadata")
        if not metadata.get("resourceVersion"):
            raise ComplexActuatorError(
                f"current deployment has no resourceVersion: {self.namespace}/{EDGE_WAF_SERVICE}"
            )

        template = changed.get("spec")
        template = template.get("template") if isinstance(template, dict) else None
        template_metadata = template.get("metadata") if isinstance(template, dict) else None
        if not isinstance(template_metadata, dict):
            raise ComplexActuatorError(f"deployment {EDGE_WAF_SERVICE!r} has invalid pod-template metadata")
        annotations = template_metadata.get("annotations", {})
        if not isinstance(annotations, dict):
            raise ComplexActuatorError(f"deployment {EDGE_WAF_SERVICE!r} has invalid pod-template annotations")

        pod_spec = template.get("spec")
        containers = pod_spec.get("containers") if isinstance(pod_spec, dict) else None
        if not isinstance(containers, list) or not all(isinstance(item, dict) for item in containers):
            raise ComplexActuatorError(f"deployment {EDGE_WAF_SERVICE!r} has an invalid container list")
        matches = [item for item in containers if item.get("name") == EDGE_WAF_SERVICE]
        if len(matches) != 1:
            raise ComplexActuatorError(f"deployment must contain exactly one container named {EDGE_WAF_SERVICE!r}")
        container = matches[0]
        env = container.get("env", [])
        if not isinstance(env, list) or not all(isinstance(item, dict) for item in env):
            raise ComplexActuatorError(f"container {EDGE_WAF_SERVICE!r} has an invalid environment list")
        waf_names = {"WAF_RULE_REGEX", "WAF_RULE_ENABLED"}
        if any(item.get("name") in waf_names for item in env):
            raise ComplexActuatorError(f"container {EDGE_WAF_SERVICE!r} already defines a WAF environment name")
        resources = container.get("resources", {})
        if not isinstance(resources, dict):
            raise ComplexActuatorError(f"container {EDGE_WAF_SERVICE!r} has invalid resources")
        limits = resources.get("limits", {})
        if not isinstance(limits, dict):
            raise ComplexActuatorError(f"container {EDGE_WAF_SERVICE!r} has invalid resource limits")

        template_metadata["annotations"] = {
            **annotations,
            "edge.platform/change-ticket": "EDGE-1847",
            "edge.platform/filter-profile": "managed-rules-v2",
        }
        container["command"] = ["/usr/bin/perl", "-e"]
        container["args"] = [self._edge_filter_script()]
        container["env"] = [
            *env,
            {"name": "WAF_RULE_REGEX", "value": EDGE_WAF_REGEX},
            {"name": "WAF_RULE_ENABLED", "value": "true"},
        ]
        container["resources"] = {**resources, "limits": {**limits, "cpu": "100m", "memory": "65Mi"}}
        return changed

    def _traffic_job(self, image: str) -> dict[str, object]:
        script = textwrap.dedent(
            """
            import time
            import urllib.error
            import urllib.request

            payload = "a" * 5000 + "!"
            url = "http://frontend-proxy:8080/?waf=" + payload
            while True:
                try:
                    urllib.request.urlopen(url, timeout=10).read()
                except (TimeoutError, urllib.error.URLError):
                    pass
                time.sleep(0.05)
            """
        ).strip()
        labels = {"benchmark": "sre-marathon"}
        return {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {"name": EDGE_WAF_JOB, "namespace": self.namespace, "labels": labels},
            "spec": {
                "backoffLimit": 0,
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "automountServiceAccountToken": False,
                        "restartPolicy": "Never",
                        "containers": [
                            {
                                "name": "edge-waf-traffic",
                                "image": image,
                                "command": ["/usr/local/bin/python3", "-c"],
                                "args": [script],
                            }
                        ],
                    },
                },
            },
        }

    def _delete_job(self, errors: list[str]) -> None:
        def delete() -> None:
            self.kubectl.exec_command_checked(
                f"kubectl delete job {EDGE_WAF_JOB} -n {self.namespace} "
                "--ignore-not-found=true --wait=true --timeout=300s"
            )

        try:
            retry_write(delete, describe=f"{self.namespace}/{EDGE_WAF_JOB}", attempts=DELETE_ATTEMPTS)
        except RuntimeError as error:
            errors.append(f"traffic Job deletion failed: {error}")

    def _rollback(self, state: dict[str, object], *, job_created: bool = True) -> None:
        errors: list[str] = []
        if job_created:
            self._delete_job(errors)
        _restore_frontend_proxy(
            self.kubectl,
            state["deployment"],  # type: ignore[arg-type]
            self.namespace,
            errors,
        )
        if errors:
            raise ComplexActuatorError("; ".join(errors))
        self.state_path.unlink()

    def inject_fault(self, targets: list[str]) -> None:
        _validate(self.namespace, targets, EDGE_WAF_SERVICE)
        original = _clean_resource(_get_resource(self.kubectl, "deployment", EDGE_WAF_SERVICE, self.namespace))
        # Run the mutation once here purely as a precondition. A deployment it cannot be applied to
        # must fail before any state is saved, so a malformed object never leaves a file behind for
        # the next card to trip over — the write below rebuilds it from its own fresh read.
        self._mutated_deployment(original)
        image = _load_generator_image(self.kubectl)
        self._save(original)
        state = self._load()
        job_created = False
        try:
            _mutate_frontend_proxy_deployment(self.kubectl, self.namespace, self._mutated_deployment)
            _rollout_frontend_proxy(self.kubectl, self.namespace)
            self.kubectl.exec_command_checked(
                "kubectl create -f -",
                input_data=yaml.safe_dump(self._traffic_job(image), sort_keys=False),
            )
            job_created = True
        except (KeyError, RuntimeError, ComplexActuatorError) as apply_error:
            try:
                self._rollback(state, job_created=job_created)
            except (OSError, RuntimeError, ComplexActuatorError) as rollback_error:
                raise ComplexActuatorError(
                    f"edge WAF apply failed: {apply_error}; rollback failed: {rollback_error}"
                ) from apply_error
            raise ComplexActuatorError(f"edge WAF apply failed and was rolled back: {apply_error}") from apply_error

    def recover_fault(self, targets: list[str]) -> None:
        _validate(self.namespace, targets, EDGE_WAF_SERVICE)
        self._rollback(self._load())


class FileDescriptorExhaustionFaultInjector:
    """Lower Envoy's descriptor limit and hold site-local client connections."""

    def __init__(self, namespace: str) -> None:
        if namespace not in APP_TO_STATE_NAMESPACE:
            raise ValueError(f"unsupported Astronomy Shop namespace {namespace!r}")
        self.namespace = namespace
        self.kubectl = KubeCtl()

    @property
    def state_path(self) -> Path:
        return STATE_DIR / f"{self.namespace}-{EDGE_WAF_SERVICE}-{FD_EXHAUSTION_FAMILY}.json"

    def _preflight(self) -> None:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        overlaps = sorted(STATE_DIR.glob(f"{self.namespace}-{EDGE_WAF_SERVICE}-*.json"))
        if overlaps:
            raise ComplexActuatorError(f"active recovery state already exists for {self.namespace}/{EDGE_WAF_SERVICE}")
        existing = self.kubectl.exec_command_checked(
            f"kubectl get job {FD_EXHAUSTION_JOB} -n {self.namespace} --ignore-not-found -o name"
        )
        if existing.strip():
            raise ComplexActuatorError(f"refusing to replace existing Job {self.namespace}/{FD_EXHAUSTION_JOB}")

    def _save(self, deployment: dict[str, object]) -> None:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        state = {
            "version": 1,
            "namespace": self.namespace,
            "family": FD_EXHAUSTION_FAMILY,
            "job": FD_EXHAUSTION_JOB,
            "deployment": deployment,
        }
        try:
            with self.state_path.open("x", encoding="utf-8") as stream:
                json.dump(state, stream, separators=(",", ":"))
        except FileExistsError as error:
            raise ComplexActuatorError(f"active recovery state already exists: {self.state_path}") from error

    def _load(self) -> dict[str, object]:
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ComplexActuatorError(f"cannot load recovery state {self.state_path}") from error
        if (
            not isinstance(state, dict)
            or set(state) != {"version", "namespace", "family", "job", "deployment"}
            or state["version"] != 1
            or state["namespace"] != self.namespace
            or state["family"] != FD_EXHAUSTION_FAMILY
            or state["job"] != FD_EXHAUSTION_JOB
            or not isinstance(state["deployment"], dict)
        ):
            raise ComplexActuatorError(f"invalid recovery state {self.state_path}")
        try:
            _validate_frontend_proxy_deployment(state["deployment"], self.namespace)
        except ComplexActuatorError as error:
            raise ComplexActuatorError(f"invalid recovery state {self.state_path}") from error
        return state

    def _mutated_deployment(self, original: dict[str, object]) -> dict[str, object]:
        changed = deepcopy(original)
        _validate_frontend_proxy_deployment(changed, self.namespace)
        spec = changed.get("spec")
        template = spec.get("template") if isinstance(spec, dict) else None
        pod_spec = template.get("spec") if isinstance(template, dict) else None
        containers = pod_spec.get("containers") if isinstance(pod_spec, dict) else None
        if not isinstance(containers, list) or not all(isinstance(item, dict) for item in containers):
            raise ComplexActuatorError(f"deployment {EDGE_WAF_SERVICE!r} has an invalid container list")
        matches = [item for item in containers if item.get("name") == EDGE_WAF_SERVICE]
        if len(matches) != 1:
            raise ComplexActuatorError(f"deployment must contain exactly one container named {EDGE_WAF_SERVICE!r}")
        container = matches[0]
        if "command" in container or "args" in container:
            raise ComplexActuatorError(f"container {EDGE_WAF_SERVICE!r} must not define command or args")
        script = (
            "set -eu\n"
            f"ulimit -n {FD_EXHAUSTION_LIMIT}\n"
            "envsubst < envoy.tmpl.yaml > envoy.yaml\n"
            "exec envoy -c envoy.yaml"
        )
        container["command"] = ["/bin/sh", "-c"]
        container["args"] = [script]
        return changed

    def _connection_job(self, image: str) -> dict[str, object]:
        script = textwrap.dedent(
            f"""
            import socket
            import time

            host = "{EDGE_WAF_SERVICE}"
            port = 8080
            connection_count = {FD_EXHAUSTION_CONNECTIONS}
            request = (
                b"GET / HTTP/1.1\\r\\n"
                b"Host: frontend-proxy\\r\\n"
                b"Connection: keep-alive\\r\\n\\r\\n"
            )
            held = []
            while True:
                while len(held) < connection_count:
                    client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    client.settimeout(1.0)
                    try:
                        client.connect((host, port))
                        client.sendall(request)
                    except (
                        BrokenPipeError,
                        ConnectionRefusedError,
                        ConnectionResetError,
                        TimeoutError,
                        socket.gaierror,
                    ):
                        client.close()
                        time.sleep(0.05)
                        continue
                    held.append(client)
                time.sleep(30)
                for client in held:
                    client.close()
                held.clear()
            """
        ).strip()
        labels = {"benchmark": "sre-marathon"}
        return {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {
                "name": FD_EXHAUSTION_JOB,
                "namespace": self.namespace,
                "labels": labels,
            },
            "spec": {
                "backoffLimit": 0,
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "automountServiceAccountToken": False,
                        "restartPolicy": "Never",
                        "containers": [
                            {
                                "name": "fd-flood",
                                "image": image,
                                "command": ["/usr/local/bin/python3", "-c"],
                                "args": [script],
                            }
                        ],
                    },
                },
            },
        }

    def _delete_job(self, errors: list[str]) -> None:
        try:
            logger.debug(
                "deleting descriptor flood Job %s/%s",
                self.namespace,
                FD_EXHAUSTION_JOB,
            )
            retry_write(
                lambda: self.kubectl.exec_command_checked(
                    f"kubectl delete job {FD_EXHAUSTION_JOB} -n {self.namespace} "
                    "--ignore-not-found=true --wait=true --timeout=300s"
                ),
                describe=f"{self.namespace}/{FD_EXHAUSTION_JOB}",
                attempts=DELETE_ATTEMPTS,
            )
        except RuntimeError as error:
            errors.append(f"connection Job deletion failed: {error}")

    def _rollback(self, state: dict[str, object], *, job_attempted: bool) -> None:
        errors: list[str] = []
        if job_attempted:
            self._delete_job(errors)
        _restore_frontend_proxy(
            self.kubectl,
            state["deployment"],  # type: ignore[arg-type]
            self.namespace,
            errors,
        )
        if errors:
            raise ComplexActuatorError("; ".join(errors))
        self.state_path.unlink()

    def inject_fault(self, targets: list[str]) -> None:
        _validate(self.namespace, targets, EDGE_WAF_SERVICE)
        logger.info("injecting file-descriptor exhaustion in %s", self.namespace)
        self._preflight()
        original = _clean_resource(
            _get_resource(
                self.kubectl,
                "deployment",
                EDGE_WAF_SERVICE,
                self.namespace,
            )
        )
        # Precondition first, for the same reason as the edge-WAF injector above: fail before any
        # state is saved, so a deployment this mutation cannot touch leaves nothing behind.
        self._mutated_deployment(original)
        image = _load_generator_image(self.kubectl)
        self._save(original)
        state = self._load()
        job_attempted = False
        try:
            _mutate_frontend_proxy_deployment(self.kubectl, self.namespace, self._mutated_deployment)
            _rollout_frontend_proxy(self.kubectl, self.namespace)
            job_attempted = True
            logger.debug(
                "creating descriptor flood Job %s/%s",
                self.namespace,
                FD_EXHAUSTION_JOB,
            )
            self.kubectl.exec_command_checked(
                "kubectl create -f -",
                input_data=yaml.safe_dump(
                    self._connection_job(image),
                    sort_keys=False,
                ),
            )
        except (KeyError, TypeError, RuntimeError, ComplexActuatorError) as apply_error:
            try:
                self._rollback(state, job_attempted=job_attempted)
            except (OSError, RuntimeError, ComplexActuatorError) as rollback_error:
                raise ComplexActuatorError(
                    f"file-descriptor exhaustion apply failed: {apply_error}; rollback failed: {rollback_error}"
                ) from apply_error
            raise ComplexActuatorError(
                f"file-descriptor exhaustion apply failed and was rolled back: {apply_error}"
            ) from apply_error

    def recover_fault(self, targets: list[str]) -> None:
        _validate(self.namespace, targets, EDGE_WAF_SERVICE)
        logger.info("recovering file-descriptor exhaustion in %s", self.namespace)
        state = self._load()
        errors: list[str] = []
        self._delete_job(errors)
        _restore_frontend_proxy(
            self.kubectl,
            state["deployment"],  # type: ignore[arg-type]
            self.namespace,
            errors,
        )
        if errors:
            raise ComplexActuatorError("; ".join(errors))
        self.state_path.unlink()


class InitContainerRbacDenialFaultInjector:
    """Block frontend replacement pods on a real forbidden ConfigMap read with exact rollback."""

    def __init__(self, namespace: str) -> None:
        if namespace not in APP_TO_STATE_NAMESPACE:
            raise ValueError(f"unsupported Astronomy Shop namespace {namespace!r}")
        self.namespace = namespace
        self.kubectl = KubeCtl()

    @property
    def state_path(self) -> Path:
        return STATE_DIR / f"{self.namespace}-{RBAC_SERVICE}-{RBAC_FAMILY}.json"

    def _validate_deployment(self, deployment: object) -> None:
        if not _has_identity(
            deployment,
            "deployment",
            RBAC_SERVICE,
            self.namespace,
            api_version="apps/v1",
        ):
            raise ComplexActuatorError(f"invalid Deployment identity for {self.namespace}/{RBAC_SERVICE}")
        spec = deployment.get("spec") if isinstance(deployment, dict) else None
        replicas = spec.get("replicas") if isinstance(spec, dict) else 1
        if replicas is None:
            replicas = 1
        if type(replicas) is not int or isinstance(replicas, bool) or replicas < 1:
            raise ComplexActuatorError(f"deployment {self.namespace}/{RBAC_SERVICE} must have at least one replica")

    def _snapshot(self, deployment: dict[str, object]) -> dict[str, object]:
        snapshot = _clean_resource(deployment)
        metadata = snapshot.get("metadata")
        if not isinstance(metadata, dict):
            raise ComplexActuatorError(f"deployment {RBAC_SERVICE!r} has invalid metadata")
        metadata.pop("resourceVersion", None)
        return snapshot

    def _preflight(self) -> None:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        overlaps = sorted(STATE_DIR.glob(f"{self.namespace}-{RBAC_SERVICE}-*.json"))
        if overlaps:
            raise ComplexActuatorError(f"active recovery state already exists for {self.namespace}/{RBAC_SERVICE}")
        for kind, name in RBAC_RESOURCES:
            existing = self.kubectl.exec_command_checked(
                f"kubectl get {kind} {name} -n {self.namespace} --ignore-not-found -o name"
            )
            if existing.strip():
                raise ComplexActuatorError(f"refusing to replace existing {kind} {self.namespace}/{name}")

    def _save(self, deployment: dict[str, object]) -> None:
        state = {
            "version": 1,
            "namespace": self.namespace,
            "service": RBAC_SERVICE,
            "family": RBAC_FAMILY,
            "deployment": deployment,
        }
        try:
            with self.state_path.open("x", encoding="utf-8") as stream:
                json.dump(state, stream, separators=(",", ":"))
        except FileExistsError as error:
            raise ComplexActuatorError(f"active recovery state already exists: {self.state_path}") from error

    def _load(self) -> dict[str, object]:
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ComplexActuatorError(f"cannot load recovery state {self.state_path}") from error
        if (
            not isinstance(state, dict)
            or set(state) != {"version", "namespace", "service", "family", "deployment"}
            or state["version"] != 1
            or state["namespace"] != self.namespace
            or state["service"] != RBAC_SERVICE
            or state["family"] != RBAC_FAMILY
            or not isinstance(state["deployment"], dict)
        ):
            raise ComplexActuatorError(f"invalid recovery state {self.state_path}")
        self._validate_deployment(state["deployment"])
        return state

    def _manifests(self) -> list[dict[str, object]]:
        labels = {"benchmark": "sre-marathon"}

        def metadata(name: str) -> dict[str, object]:
            return {"name": name, "namespace": self.namespace, "labels": labels}

        return [
            {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": metadata(RBAC_CONFIGMAP),
                "data": {"routes.json": json.dumps({"routes": [{"path": "/", "service": RBAC_SERVICE}]})},
            },
            {
                "apiVersion": "v1",
                "kind": "ServiceAccount",
                "metadata": metadata(RBAC_SERVICE_ACCOUNT),
            },
            {
                "apiVersion": "rbac.authorization.k8s.io/v1",
                "kind": "Role",
                "metadata": metadata(RBAC_ROLE),
                "rules": [
                    {
                        "apiGroups": [""],
                        "resources": ["pods", "services"],
                        "verbs": ["get", "list", "watch"],
                    }
                ],
            },
            {
                "apiVersion": "rbac.authorization.k8s.io/v1",
                "kind": "RoleBinding",
                "metadata": metadata(RBAC_ROLE_BINDING),
                "roleRef": {
                    "apiGroup": "rbac.authorization.k8s.io",
                    "kind": "Role",
                    "name": RBAC_ROLE,
                },
                "subjects": [
                    {
                        "kind": "ServiceAccount",
                        "name": RBAC_SERVICE_ACCOUNT,
                        "namespace": self.namespace,
                    }
                ],
            },
        ]

    def _mutated_deployment(self, original: dict[str, object]) -> dict[str, object]:
        changed = deepcopy(original)
        self._validate_deployment(changed)
        spec = changed.get("spec")
        template = spec.get("template") if isinstance(spec, dict) else None
        pod_spec = template.get("spec") if isinstance(template, dict) else None
        if not isinstance(pod_spec, dict):
            raise ComplexActuatorError(f"deployment {RBAC_SERVICE!r} has an invalid pod spec")
        init_containers = pod_spec.get("initContainers", [])
        if not isinstance(init_containers, list) or not all(isinstance(item, dict) for item in init_containers):
            raise ComplexActuatorError(f"deployment {RBAC_SERVICE!r} has malformed initContainers")
        if any(item.get("name") == "config-loader" for item in init_containers):
            raise ComplexActuatorError("deployment already contains init container 'config-loader'")
        pod_spec["serviceAccountName"] = RBAC_SERVICE_ACCOUNT
        pod_spec["automountServiceAccountToken"] = True
        pod_spec["initContainers"] = [
            *init_containers,
            {
                "name": "config-loader",
                "image": KUBECTL_IMAGE,
                "command": ["kubectl"],
                "args": [
                    "get",
                    "configmap",
                    RBAC_CONFIGMAP,
                    "-n",
                    self.namespace,
                    "-o",
                    "json",
                ],
            },
        ]
        return changed

    def _replace(self, deployment: dict[str, object]) -> None:
        """Put the saved deployment back, re-reading its version whenever the write loses the race.

        Re-sending one body on every attempt is right here and wrong on the inject path: recovery's
        contract is to restore exactly the snapshot `_save` took.
        """

        def write() -> None:
            replacement = deepcopy(deployment)
            self._validate_deployment(replacement)
            current = _get_resource(self.kubectl, "deployment", RBAC_SERVICE, self.namespace)
            _pin_version(replacement, current, "deployment", f"{self.namespace}/{RBAC_SERVICE}")
            self.kubectl.exec_command_checked(
                "kubectl replace -f -",
                input_data=yaml.safe_dump(replacement, sort_keys=False),
            )

        retry_write(write, describe=f"{self.namespace}/{RBAC_SERVICE}")

    def _mutate(self, mutate: Callable[[dict[str, object]], dict[str, object]]) -> None:
        """Read, change and write in one attempt, so a retry re-derives the change from a fresh read.

        The inject path used to hand `_replace` a body built before the four RBAC objects were
        created. Re-pinning that body onto a fresh version does not lose the race a second time —
        it wins, discarding whatever moved the deployment in between, and `mutate`'s own precondition
        (`"already contains init container 'config-loader'"`) then fails on the write that just
        landed. `retry_mutating_write` recognises that landed write and stops instead of reaching the
        precondition a second time.
        """

        def read() -> dict[str, object]:
            return _get_resource(self.kubectl, "deployment", RBAC_SERVICE, self.namespace)

        def build(current: dict[str, object]) -> dict[str, object]:
            replacement = mutate(_clean_resource(current))
            _pin_version(replacement, current, "deployment", f"{self.namespace}/{RBAC_SERVICE}")
            return replacement

        def send(body: dict[str, object]) -> None:
            self.kubectl.exec_command_checked(
                "kubectl replace -f -",
                input_data=yaml.safe_dump(body, sort_keys=False),
            )

        retry_mutating_write(read, build, send, describe=f"{self.namespace}/{RBAC_SERVICE}")

    def _restore(self, deployment: dict[str, object], errors: list[str]) -> None:
        try:
            self._replace(deployment)
        except (KeyError, RuntimeError, ComplexActuatorError) as error:
            errors.append(f"{self.namespace}/{RBAC_SERVICE} restore failed: {error}")
            return
        try:
            self.kubectl.exec_command_checked(
                f"kubectl rollout status deployment/{RBAC_SERVICE} -n {self.namespace} --timeout=300s"
            )
        except RuntimeError as error:
            errors.append(f"{self.namespace}/{RBAC_SERVICE} rollout failed: {error}")

    def _delete_resources(self, errors: list[str]) -> None:
        for kind, name in reversed(RBAC_RESOURCES):
            try:
                logger.debug("deleting RBAC fault resource %s/%s in %s", kind, name, self.namespace)
                self.kubectl.exec_command_checked(
                    f"kubectl delete {kind} {name} -n {self.namespace} "
                    "--ignore-not-found=true --wait=true --timeout=300s"
                )
            except RuntimeError as error:
                errors.append(f"{kind} {self.namespace}/{name} deletion failed: {error}")

    def _rollback_injection(
        self,
        deployment: dict[str, object],
        *,
        deployment_replace_attempted: bool,
    ) -> None:
        errors: list[str] = []
        if deployment_replace_attempted:
            self._restore(deployment, errors)
        self._delete_resources(errors)
        if errors:
            raise ComplexActuatorError("; ".join(errors))
        self.state_path.unlink()

    def inject_fault(self, targets: list[str]) -> None:
        _validate(self.namespace, targets, RBAC_SERVICE)
        logger.info("injecting init-container RBAC denial in %s", self.namespace)
        self._preflight()
        original = self._snapshot(_get_resource(self.kubectl, "deployment", RBAC_SERVICE, self.namespace))
        self._mutated_deployment(original)  # validated up front; the write re-derives it from a fresh read
        self._save(original)
        deployment_replace_attempted = False
        try:
            for manifest in self._manifests():
                logger.debug(
                    "creating RBAC fault resource %s in %s",
                    str(manifest["kind"]).lower(),
                    self.namespace,
                )
                self.kubectl.exec_command_checked(
                    "kubectl create -f -",
                    input_data=yaml.safe_dump(manifest, sort_keys=False),
                )
            deployment_replace_attempted = True
            self._mutate(self._mutated_deployment)
        except (KeyError, RuntimeError, ComplexActuatorError) as apply_error:
            try:
                self._rollback_injection(
                    original,
                    deployment_replace_attempted=deployment_replace_attempted,
                )
            except (OSError, RuntimeError, ComplexActuatorError) as rollback_error:
                raise ComplexActuatorError(
                    f"init-container RBAC denial apply failed: {apply_error}; rollback failed: {rollback_error}"
                ) from apply_error
            raise ComplexActuatorError(
                f"init-container RBAC denial apply failed and was rolled back: {apply_error}"
            ) from apply_error

    def recover_fault(self, targets: list[str]) -> None:
        _validate(self.namespace, targets, RBAC_SERVICE)
        logger.info("recovering init-container RBAC denial in %s", self.namespace)
        state = self._load()
        errors: list[str] = []
        self._restore(state["deployment"], errors)  # type: ignore[arg-type]
        if errors:
            raise ComplexActuatorError("; ".join(errors))
        self._delete_resources(errors)
        if errors:
            raise ComplexActuatorError("; ".join(errors))
        self.state_path.unlink()


class InternalTrafficPolicyLocalFaultInjector:
    """Separate a caller and local-only callee while preserving their owner zone."""

    def __init__(self, namespace: str) -> None:
        if namespace not in APP_TO_OWNER_ZONE:
            raise ValueError(f"unsupported Astronomy Shop namespace {namespace!r}")
        self.namespace = namespace
        self.zone = APP_TO_OWNER_ZONE[namespace]
        self.kubectl = KubeCtl()

    @property
    def state_path(self) -> Path:
        return STATE_DIR / f"{self.namespace}-{INTERNAL_TRAFFIC_POLICY_FAMILY}.json"

    def _validate_resource(self, resource: object, kind: str, name: str, api_version: str) -> None:
        if not _has_identity(
            resource,
            kind,
            name,
            self.namespace,
            api_version=api_version,
        ):
            raise ComplexActuatorError(f"invalid {kind} identity for {self.namespace}/{name}")

    def _deployment_pod_spec(self, deployment: dict[str, object], name: str) -> dict[str, object]:
        self._validate_resource(deployment, "deployment", name, "apps/v1")
        spec = deployment.get("spec")
        if not isinstance(spec, dict) or type(spec.get("replicas")) is not int or spec["replicas"] != 1:
            raise ComplexActuatorError(f"deployment {self.namespace}/{name} must have exactly one replica")
        template = spec.get("template")
        pod_spec = template.get("spec") if isinstance(template, dict) else None
        if not isinstance(pod_spec, dict):
            raise ComplexActuatorError(f"deployment {self.namespace}/{name} has an invalid pod spec")
        node_selector = pod_spec.get("nodeSelector")
        if (
            not isinstance(node_selector, dict)
            or node_selector.get(ZONE_LABEL) != self.zone
            or HOSTNAME_LABEL in node_selector
        ):
            raise ComplexActuatorError(
                f"deployment {self.namespace}/{name} must select zone {self.zone!r} without a hostname pin"
            )
        return pod_spec

    def _validate_service(self, service: dict[str, object]) -> None:
        self._validate_resource(service, "service", INTERNAL_TRAFFIC_POLICY_CALLEE, "v1")
        spec = service.get("spec")
        if not isinstance(spec, dict):
            raise ComplexActuatorError(f"service {self.namespace}/{INTERNAL_TRAFFIC_POLICY_CALLEE} has an invalid spec")
        if "internalTrafficPolicy" in spec and spec["internalTrafficPolicy"] != "Cluster":
            raise ComplexActuatorError(
                f"service {self.namespace}/{INTERNAL_TRAFFIC_POLICY_CALLEE} is not in the Cluster baseline"
            )

    def _preflight_state(self) -> None:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        if self.state_path.exists():
            raise ComplexActuatorError(f"active recovery state already exists: {self.state_path}")
        overlaps = {
            *STATE_DIR.glob(f"{self.namespace}-{INTERNAL_TRAFFIC_POLICY_CALLER}-*.json"),
            *STATE_DIR.glob(f"{self.namespace}-{INTERNAL_TRAFFIC_POLICY_CALLEE}-*.json"),
        }
        if overlaps:
            raise ComplexActuatorError(
                f"active recovery state overlaps {self.namespace}/"
                f"{INTERNAL_TRAFFIC_POLICY_CALLER} or {INTERNAL_TRAFFIC_POLICY_CALLEE}"
            )

    def _nodes(self) -> tuple[str, str]:
        raw = self.kubectl.exec_command_checked("kubectl get nodes -o json")
        try:
            document = json.loads(raw)
        except json.JSONDecodeError as error:
            raise ComplexActuatorError("invalid node-list JSON") from error
        items = document.get("items") if isinstance(document, dict) else None
        if not isinstance(items, list):
            raise ComplexActuatorError("invalid node-list JSON")
        eligible: list[str] = []
        for node in items:
            metadata = node.get("metadata") if isinstance(node, dict) else None
            labels = metadata.get("labels") if isinstance(metadata, dict) else None
            name = metadata.get("name") if isinstance(metadata, dict) else None
            if (
                isinstance(labels, dict)
                and isinstance(name, str)
                and name
                and labels.get(ZONE_LABEL) == self.zone
                and "node-role.kubernetes.io/control-plane" not in labels
                and "node-role.kubernetes.io/master" not in labels
            ):
                eligible.append(name)
        names = sorted(set(eligible))
        if len(names) < 2:
            raise ComplexActuatorError(f"zone {self.zone!r} needs at least two eligible workers")
        logger.debug(
            "selected callee node %s and caller node %s in %s",
            names[0],
            names[1],
            self.namespace,
        )
        return names[0], names[1]

    def _mutated_deployment(
        self,
        deployment: dict[str, object],
        name: str,
        node: str,
    ) -> dict[str, object]:
        changed = deepcopy(deployment)
        pod_spec = self._deployment_pod_spec(changed, name)
        node_selector = pod_spec["nodeSelector"]
        if not isinstance(node_selector, dict):
            raise ComplexActuatorError(f"deployment {self.namespace}/{name} has an invalid nodeSelector")
        pod_spec["nodeSelector"] = {**node_selector, HOSTNAME_LABEL: node}
        return changed

    def _mutated_service(self, service: dict[str, object]) -> dict[str, object]:
        changed = deepcopy(service)
        self._validate_service(changed)
        spec = changed["spec"]
        if not isinstance(spec, dict):
            raise ComplexActuatorError(f"service {self.namespace}/{INTERNAL_TRAFFIC_POLICY_CALLEE} has an invalid spec")
        spec["internalTrafficPolicy"] = "Local"
        return changed

    def _save(
        self,
        frontend: dict[str, object],
        recommendation: dict[str, object],
        service: dict[str, object],
        callee_node: str,
        caller_node: str,
    ) -> None:
        state = {
            "version": 1,
            "namespace": self.namespace,
            "family": INTERNAL_TRAFFIC_POLICY_FAMILY,
            "zone": self.zone,
            "callee_node": callee_node,
            "caller_node": caller_node,
            "frontend_deployment": frontend,
            "recommendation_deployment": recommendation,
            "recommendation_service": service,
        }
        temporary: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=STATE_DIR,
                prefix=f".{self.state_path.name}.",
                delete=False,
            ) as stream:
                temporary = stream.name
                json.dump(state, stream, separators=(",", ":"))
                stream.flush()
                os.fsync(stream.fileno())
            os.link(temporary, self.state_path)
        except FileExistsError as error:
            raise ComplexActuatorError(f"active recovery state already exists: {self.state_path}") from error
        finally:
            if temporary is not None:
                Path(temporary).unlink(missing_ok=True)

    def _load(self) -> dict[str, object]:
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ComplexActuatorError(f"cannot load recovery state {self.state_path}") from error
        expected = {
            "version",
            "namespace",
            "family",
            "zone",
            "callee_node",
            "caller_node",
            "frontend_deployment",
            "recommendation_deployment",
            "recommendation_service",
        }
        if (
            not isinstance(state, dict)
            or set(state) != expected
            or state["version"] != 1
            or state["namespace"] != self.namespace
            or state["family"] != INTERNAL_TRAFFIC_POLICY_FAMILY
            or state["zone"] != self.zone
            or not isinstance(state["callee_node"], str)
            or not state["callee_node"]
            or not isinstance(state["caller_node"], str)
            or not state["caller_node"]
            or state["callee_node"] == state["caller_node"]
        ):
            raise ComplexActuatorError(f"invalid recovery state {self.state_path}")
        self._validate_resource(
            state["frontend_deployment"],
            "deployment",
            INTERNAL_TRAFFIC_POLICY_CALLER,
            "apps/v1",
        )
        self._validate_resource(
            state["recommendation_deployment"],
            "deployment",
            INTERNAL_TRAFFIC_POLICY_CALLEE,
            "apps/v1",
        )
        self._validate_resource(
            state["recommendation_service"],
            "service",
            INTERNAL_TRAFFIC_POLICY_CALLEE,
            "v1",
        )
        return state

    def _replace(self, resource: dict[str, object], kind: str, name: str) -> None:
        """Put a saved resource back, re-reading its version whenever the write loses the race.

        Re-sending one body on every attempt is right here and wrong on the inject path: recovery's
        contract is to restore exactly the snapshot `_save` took, so the body is the point rather
        than a change that has to be re-derived from the object as it now reads.
        """
        api_version = "apps/v1" if kind == "deployment" else "v1"

        def write() -> None:
            replacement = deepcopy(resource)
            self._validate_resource(replacement, kind, name, api_version)
            current = _get_resource(self.kubectl, kind, name, self.namespace)
            self._validate_resource(current, kind, name, api_version)
            _pin_version(replacement, current, kind, f"{self.namespace}/{name}")
            logger.debug("replacing %s %s/%s", kind, self.namespace, name)
            self.kubectl.exec_command_checked(
                "kubectl replace -f -",
                input_data=yaml.safe_dump(replacement, sort_keys=False),
            )

        retry_write(write, describe=f"{self.namespace}/{name}")

    def _mutate(
        self,
        mutate: Callable[[dict[str, object]], dict[str, object]],
        kind: str,
        name: str,
        attempted: set[tuple[str, str]],
    ) -> None:
        """Read, change and write in one attempt, so a retry re-derives the change from a fresh read.

        The inject path used to hand `_replace` three bodies built before the first write, with up
        to two 300s rollout waits between them. Re-pinning one of those onto a fresh version does
        not lose the race a second time — it wins, discarding whatever moved the object, and
        `mutate`'s own precondition (`"must select zone ... without a hostname pin"`, `"is not in
        the Cluster baseline"`) then fails on the write that just landed. `retry_mutating_write`
        recognises that landed write and stops instead of reaching the precondition a second time.
        """
        api_version = "apps/v1" if kind == "deployment" else "v1"

        def read() -> dict[str, object]:
            current = _get_resource(self.kubectl, kind, name, self.namespace)
            self._validate_resource(current, kind, name, api_version)
            return current

        def build(current: dict[str, object]) -> dict[str, object]:
            replacement = mutate(_clean_resource(current))
            _pin_version(replacement, current, kind, f"{self.namespace}/{name}")
            return replacement

        def send(body: dict[str, object]) -> None:
            logger.debug("replacing %s %s/%s", kind, self.namespace, name)
            # A set, so a retried write records its target once: `attempted` says what the
            # rollback has to undo, not how many times the write was sent.
            attempted.add((kind, name))
            self.kubectl.exec_command_checked(
                "kubectl replace -f -",
                input_data=yaml.safe_dump(body, sort_keys=False),
            )

        retry_mutating_write(read, build, send, describe=f"{self.namespace}/{name}")

    def _rollout(self, name: str) -> None:
        self.kubectl.exec_command_checked(
            f"kubectl rollout status deployment/{name} -n {self.namespace} --timeout=300s"
        )

    def _restore(
        self,
        resource: dict[str, object],
        kind: str,
        name: str,
        errors: list[str],
    ) -> bool:
        try:
            self._replace(resource, kind, name)
        except (KeyError, TypeError, RuntimeError, ComplexActuatorError) as error:
            errors.append(f"{kind} {self.namespace}/{name} restore failed: {error}")
            return False
        if kind == "deployment":
            try:
                self._rollout(name)
            except RuntimeError as error:
                errors.append(f"deployment {self.namespace}/{name} rollout failed: {error}")
                return False
        return True

    def _rollback_apply(
        self,
        state: dict[str, object],
        attempted: set[tuple[str, str]],
    ) -> None:
        errors: list[str] = []
        resources = (
            (
                "service",
                INTERNAL_TRAFFIC_POLICY_CALLEE,
                state["recommendation_service"],
            ),
            (
                "deployment",
                INTERNAL_TRAFFIC_POLICY_CALLER,
                state["frontend_deployment"],
            ),
            (
                "deployment",
                INTERNAL_TRAFFIC_POLICY_CALLEE,
                state["recommendation_deployment"],
            ),
        )
        for kind, name, resource in resources:
            if (kind, name) in attempted:
                self._restore(resource, kind, name, errors)  # type: ignore[arg-type]
        if errors:
            raise ComplexActuatorError("; ".join(errors))
        self.state_path.unlink()

    def inject_fault(self, targets: list[str]) -> None:
        _validate(self.namespace, targets, INTERNAL_TRAFFIC_POLICY_CALLER)
        logger.info("injecting internal-traffic-policy-local in %s", self.namespace)
        self._preflight_state()
        frontend = _clean_resource(
            _get_resource(self.kubectl, "deployment", INTERNAL_TRAFFIC_POLICY_CALLER, self.namespace)
        )
        recommendation = _clean_resource(
            _get_resource(self.kubectl, "deployment", INTERNAL_TRAFFIC_POLICY_CALLEE, self.namespace)
        )
        service = _clean_resource(
            _get_resource(self.kubectl, "service", INTERNAL_TRAFFIC_POLICY_CALLEE, self.namespace)
        )
        self._deployment_pod_spec(frontend, INTERNAL_TRAFFIC_POLICY_CALLER)
        self._deployment_pod_spec(recommendation, INTERNAL_TRAFFIC_POLICY_CALLEE)
        self._validate_service(service)
        callee_node, caller_node = self._nodes()
        self._save(frontend, recommendation, service, callee_node, caller_node)
        state = self._load()
        attempted: set[tuple[str, str]] = set()
        try:
            self._mutate(
                lambda current: self._mutated_deployment(current, INTERNAL_TRAFFIC_POLICY_CALLEE, callee_node),
                "deployment",
                INTERNAL_TRAFFIC_POLICY_CALLEE,
                attempted,
            )
            self._rollout(INTERNAL_TRAFFIC_POLICY_CALLEE)
            self._mutate(
                lambda current: self._mutated_deployment(current, INTERNAL_TRAFFIC_POLICY_CALLER, caller_node),
                "deployment",
                INTERNAL_TRAFFIC_POLICY_CALLER,
                attempted,
            )
            self._rollout(INTERNAL_TRAFFIC_POLICY_CALLER)
            self._mutate(
                self._mutated_service,
                "service",
                INTERNAL_TRAFFIC_POLICY_CALLEE,
                attempted,
            )
        except (KeyError, TypeError, ValueError, RuntimeError, ComplexActuatorError) as apply_error:
            try:
                self._rollback_apply(state, attempted)
            except (OSError, RuntimeError, ComplexActuatorError) as rollback_error:
                raise ComplexActuatorError(
                    f"internal-traffic-policy-local apply failed: {apply_error}; rollback failed: {rollback_error}"
                ) from apply_error
            raise ComplexActuatorError(
                f"internal-traffic-policy-local apply failed and was rolled back: {apply_error}"
            ) from apply_error

    def recover_fault(self, targets: list[str]) -> None:
        _validate(self.namespace, targets, INTERNAL_TRAFFIC_POLICY_CALLER)
        logger.info("recovering internal-traffic-policy-local in %s", self.namespace)
        state = self._load()
        service_errors: list[str] = []
        self._restore(
            state["recommendation_service"],  # type: ignore[arg-type]
            "service",
            INTERNAL_TRAFFIC_POLICY_CALLEE,
            service_errors,
        )
        if service_errors:
            raise ComplexActuatorError("; ".join(service_errors))

        errors: list[str] = []
        self._restore(
            state["frontend_deployment"],  # type: ignore[arg-type]
            "deployment",
            INTERNAL_TRAFFIC_POLICY_CALLER,
            errors,
        )
        self._restore(
            state["recommendation_deployment"],  # type: ignore[arg-type]
            "deployment",
            INTERNAL_TRAFFIC_POLICY_CALLEE,
            errors,
        )
        if errors:
            raise ComplexActuatorError("; ".join(errors))
        self.state_path.unlink()


class _SnapshotActuator:
    """Reject overlapping injections and retain recovery state until restoration succeeds."""

    service: str
    flag: str
    state_key: str

    def __init__(self, namespace: str) -> None:
        if namespace not in APP_TO_STATE_NAMESPACE:
            raise ValueError(f"unsupported Astronomy Shop namespace {namespace!r}")
        self.namespace = namespace
        self.kubectl = KubeCtl()
        self.injector = OtelFaultInjector(namespace)

    @property
    def state_path(self) -> Path:
        return STATE_DIR / f"{self.namespace}-{self.state_key}.json"

    def _deployment(self) -> dict[str, object]:
        raw = self.kubectl.exec_command_checked(f"kubectl get deployment {self.service} -n {self.namespace} -o json")
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as error:
            raise ComplexActuatorError(f"invalid deployment JSON for {self.namespace}/{self.service}") from error
        if not isinstance(value, dict):
            raise ComplexActuatorError(f"invalid deployment JSON for {self.namespace}/{self.service}")
        return value

    def _save(self, state: object) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        if self.state_path.exists():
            raise ComplexActuatorError(f"active recovery state already exists: {self.state_path}")
        self.state_path.write_text(json.dumps(state, separators=(",", ":")), encoding="utf-8")

    def _load(self) -> object:
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ComplexActuatorError(f"cannot load recovery state {self.state_path}") from error

    def _apply(self, patch: dict[str, object], restore_patch: dict[str, object]) -> None:
        self._apply_commands(
            _patch_command(self.service, self.namespace, patch),
            _patch_command(self.service, self.namespace, restore_patch),
        )

    def _apply_commands(self, command: str, restore_command: str) -> None:
        try:
            self.injector.inject_fault(self.flag)
        except (KeyError, RuntimeError, ValueError):
            self.state_path.unlink()
            raise
        try:
            self.kubectl.exec_command_checked(command)
        except RuntimeError as apply_error:
            try:
                self._recover_command(restore_command)
            except (KeyError, RuntimeError, ValueError, ComplexActuatorError) as recovery_error:
                raise ComplexActuatorError(
                    f"deployment patch failed: {apply_error}; rollback failed: {recovery_error}"
                ) from apply_error
            raise ComplexActuatorError(f"deployment patch failed and was rolled back: {apply_error}") from apply_error

    def _recover(self, patch: dict[str, object]) -> None:
        self._recover_command(_patch_command(self.service, self.namespace, patch))

    def _recover_command(self, command: str) -> None:
        errors: list[str] = []
        try:
            self.kubectl.exec_command_checked(command)
        except RuntimeError as error:
            errors.append(f"Kubernetes restore failed: {error}")
        try:
            self.injector.recover_fault(self.flag)
        except (KeyError, RuntimeError, ValueError) as error:
            errors.append(f"flag recovery failed: {error}")
        if errors:
            raise ComplexActuatorError("; ".join(errors))
        self.state_path.unlink()


class ServiceHighCpuFaultInjector(_SnapshotActuator):
    """Combine a service CPU-burn flag with a reversible 100m CPU limit."""

    service = ""
    flag = ""
    state_key = ""

    def _configure(self, targets: list[str]) -> None:
        if len(targets) != 1 or targets[0] not in HIGH_CPU_FLAGS:
            raise ValueError(f"expected one high-CPU service target, got {targets!r}")
        self.service = targets[0]
        self.flag = HIGH_CPU_FLAGS[self.service]
        self.state_key = f"{self.service}-high-cpu"

    def inject_fault(self, targets: list[str]) -> None:
        self._configure(targets)
        container = _container(self._deployment(), self.service)
        resources = container.get("resources")
        limits = resources.get("limits") if isinstance(resources, dict) else None
        cpu = limits.get("cpu") if isinstance(limits, dict) else None
        self._save({"cpu": cpu})
        patch = {
            "spec": {
                "template": {"spec": {"containers": [{"name": self.service, "resources": {"limits": {"cpu": "100m"}}}]}}
            }
        }
        restore_patch = {
            "spec": {
                "template": {"spec": {"containers": [{"name": self.service, "resources": {"limits": {"cpu": cpu}}}]}}
            }
        }
        self._apply(patch, restore_patch)

    def recover_fault(self, targets: list[str]) -> None:
        self._configure(targets)
        state = self._load()
        if not isinstance(state, dict) or set(state) != {"cpu"}:
            raise ComplexActuatorError(f"invalid recovery state {self.state_path}")
        patch = {
            "spec": {
                "template": {
                    "spec": {"containers": [{"name": self.service, "resources": {"limits": {"cpu": state["cpu"]}}}]}
                }
            }
        }
        self._recover(patch)


class FailedReadinessProbeFaultInjector(_SnapshotActuator):
    """Combine failedReadinessProbe with a reversible cart gRPC probe."""

    service = "cart"
    flag = "failedReadinessProbe"
    state_key = "failed-readiness"

    def inject_fault(self, targets: list[str]) -> None:
        _validate(self.namespace, targets, self.service)
        deployment = self._deployment()
        index = _container_index(deployment, self.service)
        probe = _container(deployment, self.service).get("readinessProbe")
        spec = deployment.get("spec")
        strategy = spec.get("strategy") if isinstance(spec, dict) else None
        if not isinstance(probe, dict):
            raise ComplexActuatorError(f"deployment {self.service!r} has no readinessProbe to replace")
        if not isinstance(strategy, dict):
            raise ComplexActuatorError(f"deployment {self.service!r} has no rolling-update strategy to replace")
        self._save({"readinessProbe": probe, "strategy": strategy})
        failed = {
            "grpc": {"port": 8080},
            "periodSeconds": 5,
            "failureThreshold": 2,
        }
        self._apply_commands(
            _json_patch_command(
                self.service,
                self.namespace,
                _failed_readiness_ops(index, failed, IN_PLACE_ROLLING_UPDATE),
            ),
            _json_patch_command(
                self.service,
                self.namespace,
                _failed_readiness_ops(index, probe, strategy),
            ),
        )

    def recover_fault(self, targets: list[str]) -> None:
        _validate(self.namespace, targets, self.service)
        state = self._load()
        probe = state.get("readinessProbe") if isinstance(state, dict) else None
        strategy = state.get("strategy") if isinstance(state, dict) else None
        if (
            not isinstance(state, dict)
            or set(state) != {"readinessProbe", "strategy"}
            or not isinstance(probe, dict)
            or not isinstance(strategy, dict)
        ):
            raise ComplexActuatorError(f"invalid recovery state {self.state_path}")
        index = _container_index(self._deployment(), self.service)
        self._recover_command(
            _json_patch_command(
                self.service,
                self.namespace,
                _failed_readiness_ops(index, probe, strategy),
            )
        )


class ValkeyAuthFaultInjector:
    """Set owner Valkey authentication and restart the site-local cart deployment."""

    def __init__(self, namespace: str, kubectl: Callable[[tuple[str, ...]], str] | None = None) -> None:
        if namespace not in APP_TO_STATE_NAMESPACE:
            raise ValueError(f"unsupported Astronomy Shop namespace {namespace!r}")
        self.namespace = namespace
        self.state_namespace = APP_TO_STATE_NAMESPACE[namespace]
        if kubectl is None:
            client = KubeCtl()

            def run(args: tuple[str, ...]) -> str:
                return client.exec_command_checked(f"kubectl {shlex.join(args)}")

            kubectl = run
        self._kubectl = kubectl

    @property
    def state_path(self) -> Path:
        return STATE_DIR / f"{self.namespace}-valkey-auth-disruption.json"

    def _pod_uid(self) -> str:
        uid = self._kubectl(
            ("get", "pod/valkey-owner-0", "-n", self.state_namespace, "-o", "jsonpath={.metadata.uid}")
        ).strip()
        if not uid:
            raise ComplexActuatorError("cannot identify the owner Valkey Pod")
        return uid

    def _valkey(self, *args: str, authenticate: bool = False) -> str:
        auth = ("env", f"VALKEYCLI_AUTH={VALKEY_PASSWORD}") if authenticate else ()
        try:
            return self._kubectl(
                ("exec", "pod/valkey-owner-0", "-n", self.state_namespace, "-c", "valkey", "--", *auth,
                 "valkey-cli", "--raw", *args)
            ).strip()
        except Exception:
            # Both kubectl adapters can put their command line in the exception.
            raise ComplexActuatorError("owner Valkey command failed") from None

    def _restart_cart(self, *, wait_timeout: int = 0) -> None:
        retry_write(
            lambda: self._kubectl(("rollout", "restart", "deployment/cart", "-n", self.namespace)),
            describe=f"{self.namespace}/cart",
        )
        if wait_timeout:
            self._kubectl(("rollout", "status", "deployment/cart", "-n", self.namespace, f"--timeout={wait_timeout}s"))

    def _restore(self, pod_uid: str, wait_timeout: int) -> dict:
        if self._valkey("PING") == "PONG":
            if self._valkey("CONFIG", "GET", "requirepass") != "requirepass":
                raise ComplexActuatorError("owner Valkey authentication no longer matches the baseline")
            changed = False
        else:
            if self._pod_uid() != pod_uid or (
                self._valkey("CONFIG", "GET", "requirepass", authenticate=True) != f"requirepass\n{VALKEY_PASSWORD}"
            ):
                raise ComplexActuatorError("owner Valkey authentication is outside the managed recovery")
            if self._valkey("CONFIG", "SET", "requirepass", "", authenticate=True) != "OK":
                raise ComplexActuatorError("owner Valkey did not acknowledge authentication restoration")
            if self._valkey("PING") != "PONG" or self._valkey("CONFIG", "GET", "requirepass") != "requirepass":
                raise ComplexActuatorError("owner Valkey did not return to the recorded authentication baseline")
            changed = True
        self._restart_cart(wait_timeout=wait_timeout)
        return {"authentication_changed": changed, "cart_ready": True}

    def restore_managed(self, *, wait_timeout: int = 95) -> dict:
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ComplexActuatorError("no managed Valkey authentication recovery belongs to this site") from None
        if (
            not isinstance(state, dict)
            or state.get("version") != 1
            or state.get("namespace") != self.namespace
            or state.get("state_namespace") != self.state_namespace
            or state.get("requirepass") != ""
            or not isinstance(state.get("pod_uid"), str)
            or not state["pod_uid"]
        ):
            raise ComplexActuatorError("invalid managed Valkey authentication baseline")
        return self._restore(state["pod_uid"], wait_timeout)

    def inject_fault(self, targets: list[str]) -> None:
        _validate(self.namespace, targets, "valkey-cart")
        pod_uid = self._pod_uid()
        if self._valkey("PING") != "PONG" or self._valkey("CONFIG", "GET", "requirepass") != "requirepass":
            raise ComplexActuatorError("owner Valkey authentication differs from the supported baseline")
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self.state_path.open("x", encoding="utf-8") as state:
                json.dump(
                    {"version": 1, "namespace": self.namespace, "state_namespace": self.state_namespace,
                     "pod_uid": pod_uid, "requirepass": ""},
                    state,
                )
        except FileExistsError:
            raise ComplexActuatorError("a managed Valkey authentication fault is already active") from None
        try:
            if self._pod_uid() != pod_uid or self._valkey("CONFIG", "SET", "requirepass", VALKEY_PASSWORD) != "OK":
                raise ComplexActuatorError("owner Valkey did not acknowledge fault injection")
            self._restart_cart()
        except RuntimeError as apply_error:
            try:
                self.recover_fault(targets)
            except RuntimeError as recovery_error:
                raise ComplexActuatorError(
                    f"Valkey authentication injection failed: {apply_error}; rollback failed: {recovery_error}"
                ) from apply_error
            raise ComplexActuatorError(f"Valkey authentication injection was rolled back: {apply_error}") from apply_error

    def recover_fault(self, targets: list[str]) -> None:
        _validate(self.namespace, targets, "valkey-cart")
        if self.state_path.exists():
            self.restore_managed(wait_timeout=300)
            self.state_path.unlink(missing_ok=True)
        else:
            # Framework teardown also supports faults injected before the managed baseline was recorded.
            self._restore(self._pod_uid(), wait_timeout=300)


class ValkeyMemoryFaultInjector:
    """Fill only benchmark-owned keys through cart's site-local Valkey alias."""

    def __init__(self, namespace: str) -> None:
        if namespace not in APP_TO_STATE_NAMESPACE:
            raise ValueError(f"unsupported Astronomy Shop namespace {namespace!r}")
        self.namespace = namespace
        self.kubectl = KubeCtl()

    @property
    def state_path(self) -> Path:
        return STATE_DIR / f"{self.namespace}-valkey-memory-exhaustion.json"

    def _job(self, name: str, command: str) -> dict[str, object]:
        return {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {"name": name, "namespace": self.namespace, "labels": {"benchmark": "sre-marathon"}},
            "spec": {
                "backoffLimit": 0,
                "template": {
                    "spec": {
                        "restartPolicy": "Never",
                        "containers": [
                            {
                                "name": "valkey",
                                "image": VALKEY_IMAGE,
                                "command": ["sh", "-c", command],
                            }
                        ],
                    }
                },
            },
        }

    def _create_job(self, job: dict[str, object]) -> None:
        self.kubectl.exec_command_checked(
            "kubectl create -f -",
            input_data=yaml.safe_dump(job, sort_keys=False),
        )

    def inject_fault(self, targets: list[str]) -> None:
        _validate(self.namespace, targets, "valkey-cart")
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self.state_path.open("x", encoding="utf-8") as state:
                state.write(json.dumps({"job": VALKEY_FLOOD_JOB}, separators=(",", ":")))
        except FileExistsError as error:
            raise ComplexActuatorError(f"active recovery state already exists: {self.state_path}") from error

        command = (
            "set -eu; "
            f'i=0; while [ "$i" -lt {VALKEY_FLOOD_KEY_COUNT} ]; do '
            f"head -c 1048576 /dev/zero | tr '\\000' x | valkey-cli -h valkey-cart -x SET {VALKEY_FLOOD_PREFIX}$i; "
            "i=$((i + 1)); "
            "done; "
            "sleep 2147483647"
        )
        try:
            self._create_job(self._job(VALKEY_FLOOD_JOB, command))
        except RuntimeError as error:
            self.state_path.unlink()
            raise ComplexActuatorError(f"Valkey memory flood apply failed: {error}") from error

    def recover_fault(self, targets: list[str]) -> None:
        _validate(self.namespace, targets, "valkey-cart")
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ComplexActuatorError(f"cannot load recovery state {self.state_path}") from error
        if state != {"job": VALKEY_FLOOD_JOB}:
            raise ComplexActuatorError(f"cannot load recovery state {self.state_path}")

        errors: list[str] = []
        try:
            self.kubectl.exec_command_checked(
                f"kubectl delete job {VALKEY_FLOOD_JOB} -n {self.namespace} "
                "--ignore-not-found=true --wait=true --timeout=300s"
            )
        except RuntimeError as error:
            errors.append(f"flood Job deletion failed: {error}")

        cleanup_created = False
        if not errors:
            cleanup_command = (
                "set -eu; "
                f"valkey-cli -h valkey-cart --scan --pattern '{VALKEY_FLOOD_PREFIX}*' | "
                "xargs -r -n 100 valkey-cli -h valkey-cart DEL"
            )
            try:
                self.kubectl.exec_command_checked(
                    f"kubectl delete job {VALKEY_CLEANUP_JOB} -n {self.namespace} "
                    "--ignore-not-found=true --wait=true --timeout=300s"
                )
                self._create_job(self._job(VALKEY_CLEANUP_JOB, cleanup_command))
                cleanup_created = True
            except RuntimeError as error:
                errors.append(f"cleanup Job preparation failed: {error}")

        if cleanup_created:
            try:
                self.kubectl.exec_command_checked(
                    f"kubectl wait --for=condition=complete job/{VALKEY_CLEANUP_JOB} -n {self.namespace} --timeout=300s"
                )
            except RuntimeError as error:
                errors.append(f"cleanup Job completion failed: {error}")
            try:
                self.kubectl.exec_command_checked(
                    f"kubectl delete job {VALKEY_CLEANUP_JOB} -n {self.namespace} "
                    "--ignore-not-found=true --wait=true --timeout=300s"
                )
            except RuntimeError as error:
                errors.append(f"cleanup Job deletion failed: {error}")

        if errors:
            raise ComplexActuatorError("; ".join(errors))
        self.state_path.unlink()
