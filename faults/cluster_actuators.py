"""Cluster-scoped Astronomy Shop actuators: GOGC, sysctl, webhooks, finalizer, preemption."""

from __future__ import annotations

import base64
import copy
import json
import os
import shlex
import subprocess
import tempfile
import textwrap
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

import yaml
from sregym.service.kubectl import KubeCtl

from faults.kube_conflict import retry_mutating_write, retry_write

APP_NAMESPACES = {"astronomy-shop-a", "astronomy-shop-b"}
STATE_DIR = Path(os.environ.get("MARATHON_FAULT_STATE_DIR", "/tmp/sre-marathon/fault-state"))
HOSTNAME_LABEL = "kubernetes.io/hostname"
GO_SERVICES = ("checkout", "payment", "product-catalog", "shipping")
GOGC_VALUE = "1"
LIMIT_RANGE_NAME = "gc-memory-guard"
GOGC_LIMIT_LABELS = {"mirage.io/managed-fault": "runtime-gogc"}
GOGC_LIMIT_QUANTITIES = {"memory": "1Gi", "cpu": "1"}
GOGC_LIMIT_SPEC = {
    "limits": [
        {"type": "Container", **{field: GOGC_LIMIT_QUANTITIES.copy() for field in ("max", "default", "defaultRequest")}}
    ]
}
SYSCTL_NAME = "net.ipv4.ip_local_port_range"
BAD_PORT_RANGE = "32000 32003"
PYTHON_IMAGE = "python:3.12-alpine"
PAUSE_IMAGE = "registry.k8s.io/pause:3.9"
WEBHOOK_LOCK = "cluster-admission-webhook.lock"
WEBHOOK_REPAIR_OWNER = "marathon.io/webhook-repair-owner"
FINALIZER_REPAIR_OWNER = "marathon.io/finalizer-repair-owner"
FINALIZER_TOKEN = "marathon-cleanup-token"
FINALIZER_NAME = "cleanup.marathon.io/pending-cleanup"
FINALIZER_READ_RULE = {"apiGroups": [""], "resources": ["configmaps"], "verbs": ["get", "list", "watch"]}
WEBHOOK_FAMILIES = {
    "admission-webhook-outage": "outage",
    "admission-webhook-tls-mismatch": "tls",
    "cumulative-admission-timeout": "timeout",
    "mutating-webhook-resource-rewrite": "mutate",
}
PRIORITY_LOCK = "cluster-priority-preemption.lock"
PRIORITY_REPAIR_OWNER = "marathon.io/priority-repair-owner"
# Mutating webhooks run sequentially. kindnet does not isolate the apiserver, so
# the backends hang in-process after a TCP readiness probe proves they are listening.
WEBHOOK_TIMEOUTS = (30, 30, 11, 9)
HANG_WEBHOOK_SERVER = textwrap.dedent(
    """\
    import json, ssl, time
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            time.sleep(60)
            raw = self.rfile.read(int(self.headers.get("content-length", "0") or 0))
            uid = ""
            try:
                uid = json.loads(raw).get("request", {}).get("uid", "")
            except Exception:
                pass
            body = json.dumps({
                "apiVersion": "admission.k8s.io/v1",
                "kind": "AdmissionReview",
                "response": {"uid": uid, "allowed": True},
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, fmt, *args):
            return

    httpd = HTTPServer(("0.0.0.0", 8443), Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain("/certs/tls.crt", "/certs/tls.key")
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    httpd.serve_forever()
    """
)
ALLOW_WEBHOOK_SERVER = textwrap.dedent(
    """\
    import json, ssl
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("content-length", "0") or 0))
            uid = ""
            try:
                uid = json.loads(raw).get("request", {}).get("uid", "")
            except Exception:
                pass
            body = json.dumps({
                "apiVersion": "admission.k8s.io/v1",
                "kind": "AdmissionReview",
                "response": {"uid": uid, "allowed": True},
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, fmt, *args):
            return

    httpd = HTTPServer(("0.0.0.0", 8443), Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain("/certs/tls.crt", "/certs/tls.key")
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    httpd.serve_forever()
    """
)
MUTATE_WEBHOOK_SERVER = textwrap.dedent(
    """\
    import base64, json, ssl
    from http.server import BaseHTTPRequestHandler, HTTPServer

    PATCH = [{"op": "add", "path": "/spec/containers/0/resources", "value": {
        "requests": {"memory": "16Mi", "cpu": "10m"},
        "limits": {"memory": "16Mi", "cpu": "500m"},
    }}]

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("content-length", "0") or 0))
            uid = ""
            try:
                uid = json.loads(raw).get("request", {}).get("uid", "")
            except Exception:
                pass
            patch = base64.b64encode(json.dumps(PATCH).encode()).decode()
            body = json.dumps({
                "apiVersion": "admission.k8s.io/v1",
                "kind": "AdmissionReview",
                "response": {
                    "uid": uid,
                    "allowed": True,
                    "patchType": "JSONPatch",
                    "patch": patch,
                },
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, fmt, *args):
            return

    httpd = HTTPServer(("0.0.0.0", 8443), Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain("/certs/tls.crt", "/certs/tls.key")
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    httpd.serve_forever()
    """
)
CONTROLLER_SCRIPT = textwrap.dedent(
    """\
    import json, os, ssl, time, urllib.error, urllib.parse, urllib.request
    from pathlib import Path

    NAMESPACE = "__NAMESPACE__"
    FINALIZER = "__FINALIZER__"
    TOKEN_FILE = Path("/var/run/secrets/kubernetes.io/serviceaccount/token")
    TLS_CONTEXT = ssl.create_default_context(cafile="/var/run/secrets/kubernetes.io/serviceaccount/ca.crt")
    API = f"https://{os.environ['KUBERNETES_SERVICE_HOST']}:{os.environ['KUBERNETES_SERVICE_PORT_HTTPS']}"

    def api_request(method, path, payload=None):
        data = None if payload is None else json.dumps(payload).encode()
        headers = {"Authorization": f"Bearer {TOKEN_FILE.read_text().strip()}", "Accept": "application/json"}
        if payload is not None:
            headers["Content-Type"] = "application/merge-patch+json"
        request = urllib.request.Request(f"{API}{path}", data=data, headers=headers, method=method)
        with urllib.request.urlopen(request, context=TLS_CONTEXT, timeout=10) as response:
            raw = response.read()
            return json.loads(raw) if raw else {}

    def reconcile():
        selector = urllib.parse.quote("app.kubernetes.io/component=marathon-cleanup", safe="")
        response = api_request("GET", f"/api/v1/namespaces/{NAMESPACE}/configmaps?labelSelector={selector}")
        for configmap in response.get("items", []):
            metadata = configmap.get("metadata", {})
            finalizers = metadata.get("finalizers", [])
            if not metadata.get("deletionTimestamp") or FINALIZER not in finalizers:
                continue
            name = metadata["name"]
            remaining = [item for item in finalizers if item != FINALIZER]
            print(f"ConfigMap {name} is Terminating; attempting controller-owned cleanup", flush=True)
            api_request(
                "PATCH",
                f"/api/v1/namespaces/{NAMESPACE}/configmaps/{urllib.parse.quote(name, safe='')}",
                {"metadata": {"finalizers": remaining}},
            )
            print(f"ConfigMap {name} cleanup completed", flush=True)

    print(f"cleanup-controller starting namespace={NAMESPACE}", flush=True)
    while True:
        try:
            reconcile()
        except urllib.error.HTTPError as error:
            if error.code == 403:
                print(
                    "cleanup-controller reconciliation failed: "
                    "Kubernetes API denied cleanup request with HTTP 403 Forbidden",
                    flush=True,
                )
            else:
                print(f"cleanup-controller reconciliation failed: Kubernetes API returned HTTP {error.code}", flush=True)
        except Exception as error:
            print(f"cleanup-controller reconciliation failed: {type(error).__name__}", flush=True)
        time.sleep(2)
    """
)


class ClusterActuatorError(RuntimeError):
    """A cluster actuator could not preserve or restore its prior state."""


def _clean(resource: dict[str, object]) -> dict[str, object]:
    clean = copy.deepcopy(resource)
    clean.pop("status", None)
    metadata = clean.get("metadata")
    if isinstance(metadata, dict):
        for field in ("creationTimestamp", "generation", "managedFields", "resourceVersion", "uid"):
            metadata.pop(field, None)
    return clean


def _site_token(namespace: str) -> str:
    return "a" if namespace.endswith("-a") else "b"


def _memory_ki(quantity: object) -> int:
    if not isinstance(quantity, str) or not quantity:
        return 0
    text = quantity.strip()
    for suffix, multiplier in (("Ki", 1), ("Mi", 1024), ("Gi", 1024 * 1024), ("Ti", 1024 * 1024 * 1024)):
        if text.endswith(suffix):
            return int(float(text[: -len(suffix)]) * multiplier)
    if text.endswith("k") or text.endswith("K"):
        return int(float(text[:-1]) * 1000 / 1024)
    if text.endswith("M"):
        return int(float(text[:-1]) * 1000 * 1000 / 1024)
    if text.endswith("G"):
        return int(float(text[:-1]) * 1000 * 1000 * 1000 / 1024)
    return int(text) // 1024


def generate_tls_material(service: str, namespace: str) -> dict[str, str]:
    """Return cert material for a webhook Service DNS name, plus an unrelated CA bundle."""

    with tempfile.TemporaryDirectory() as raw:
        directory = Path(raw)
        ca_key, ca_crt = directory / "ca.key", directory / "ca.crt"
        wrong_key, wrong_crt = directory / "wrong.key", directory / "wrong.crt"
        server_key, server_csr, server_crt, ext = (
            directory / "server.key",
            directory / "server.csr",
            directory / "server.crt",
            directory / "server.ext",
        )
        cn = f"{service}.{namespace}.svc"

        def openssl(*args: str) -> None:
            subprocess.run(["openssl", *args], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        openssl("genrsa", "-out", str(ca_key), "2048")
        openssl(
            "req",
            "-x509",
            "-new",
            "-nodes",
            "-key",
            str(ca_key),
            "-sha256",
            "-days",
            "1",
            "-subj",
            "/CN=marathon-ca",
            "-out",
            str(ca_crt),
        )
        openssl("genrsa", "-out", str(wrong_key), "2048")
        openssl(
            "req",
            "-x509",
            "-new",
            "-nodes",
            "-key",
            str(wrong_key),
            "-sha256",
            "-days",
            "1",
            "-subj",
            "/CN=marathon-wrong-ca",
            "-out",
            str(wrong_crt),
        )
        openssl("genrsa", "-out", str(server_key), "2048")
        openssl("req", "-new", "-key", str(server_key), "-subj", f"/CN={cn}", "-out", str(server_csr))
        ext.write_text(f"subjectAltName=DNS:{cn},DNS:{cn}.cluster.local\n", encoding="utf-8")
        openssl(
            "x509",
            "-req",
            "-in",
            str(server_csr),
            "-CA",
            str(ca_crt),
            "-CAkey",
            str(ca_key),
            "-CAcreateserial",
            "-out",
            str(server_crt),
            "-days",
            "1",
            "-sha256",
            "-extfile",
            str(ext),
        )
        return {
            "tls_crt_b64": base64.b64encode(server_crt.read_bytes()).decode(),
            "tls_key_b64": base64.b64encode(server_key.read_bytes()).decode(),
            "ca_bundle": base64.b64encode(ca_crt.read_bytes()).decode(),
            "wrong_ca_bundle": base64.b64encode(wrong_crt.read_bytes()).decode(),
        }


class ClusterFaultInjector:
    """Apply one cluster-scoped mutation against a single Astronomy Shop site namespace."""

    def __init__(self, namespace: str) -> None:
        if namespace not in APP_NAMESPACES:
            raise ValueError(f"unsupported Astronomy Shop namespace {namespace!r}")
        self.namespace = namespace
        self.kubectl = KubeCtl()
        self.site = _site_token(namespace)

    def _state_path(self, family: str) -> Path:
        return STATE_DIR / f"{self.namespace}-{family}.json"

    def _lock_path(self, name: str) -> Path:
        return STATE_DIR / name

    def _try_acquire(self, name: str, family: str) -> Path:
        path = self._lock_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            raise ClusterActuatorError(f"active cluster lock exists: {path}")
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(f"{self.namespace}:{family}\n")
        return path

    def _save(self, family: str, payload: dict[str, object]) -> Path:
        path = self._state_path(family)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("x", encoding="utf-8") as stream:
                json.dump({"version": 1, "namespace": self.namespace, "family": family, **payload}, stream)
        except FileExistsError as error:
            raise ClusterActuatorError(f"active recovery state already exists: {path}") from error
        return path

    def _load(self, family: str) -> dict[str, object]:
        path = self._state_path(family)
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ClusterActuatorError(f"cannot load recovery state {path}") from error
        if (
            not isinstance(state, dict)
            or state.get("version") != 1
            or state.get("namespace") != self.namespace
            or state.get("family") != family
        ):
            raise ClusterActuatorError(f"invalid recovery state {path}")
        return state

    def _json(self, *parts: str) -> Any:
        command = "kubectl " + " ".join(shlex.quote(part) for part in parts)
        raw = self.kubectl.exec_command_checked(command)
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as error:
            raise ClusterActuatorError(f"invalid JSON from {command}") from error
        return value

    def _get(self, kind: str, name: str, namespace: str | None = None) -> dict[str, object]:
        parts = ["get", kind, name, "-o", "json"]
        if namespace is not None:
            parts.extend(["-n", namespace])
        resource = self._json(*parts)
        if not isinstance(resource, dict):
            raise ClusterActuatorError(f"invalid {kind} {name}")
        return resource

    def _exists(self, kind: str, name: str, namespace: str | None = None) -> bool:
        parts = ["kubectl", "get", kind, name, "--ignore-not-found", "-o", "name"]
        if namespace is not None:
            parts.extend(["-n", namespace])
        try:
            raw = self.kubectl.exec_command_checked(" ".join(shlex.quote(part) for part in parts))
        except (KeyError, RuntimeError):
            return False
        return bool(raw.strip())

    def _create(self, resource: dict[str, object]) -> None:
        self.kubectl.exec_command_checked("kubectl create -f -", input_data=yaml.safe_dump(resource, sort_keys=False))

    def _replace(self, resource: dict[str, object]) -> None:
        self.kubectl.exec_command_checked("kubectl replace -f -", input_data=yaml.safe_dump(resource, sort_keys=False))

    def _delete(self, kind: str, name: str, namespace: str | None = None, extra: str = "") -> None:
        command = f"kubectl delete {kind} {shlex.quote(name)} --ignore-not-found --wait=false"
        if namespace is not None:
            command += f" -n {shlex.quote(namespace)}"
        if extra:
            command += f" {extra}"
        self.kubectl.exec_command_checked(command)

    def _mutate_deployment(self, name: str, mutate) -> None:
        """Write a deployment, rebuilding the change from a fresh read whenever the write loses.

        `mutate` is handed the deployment as it currently reads and returns what to write, so a
        retry is a real read-modify-write rather than a re-send of a body the object has outgrown.
        `_set_gogc` and `_set_sysctl` both refuse a deployment that already carries their change, so
        a retry following a landed-but-unacknowledged write must not reach them a second time —
        `retry_mutating_write` is what stops it once the change is already on the object.
        """

        def build(current: dict[str, object]) -> dict[str, object]:
            changed = mutate(current)
            metadata = changed.setdefault("metadata", {})
            if isinstance(metadata, dict):
                metadata["resourceVersion"] = (current.get("metadata") or {}).get("resourceVersion")
            return changed

        retry_mutating_write(
            lambda: self._get("deployment", name, self.namespace),
            build,
            self._replace,
            describe=f"{self.namespace}/{name}",
        )

    def _restore_deployment(self, original: dict[str, object]) -> None:
        """Put a deployment back, re-reading its version whenever the write loses the race.

        This had its own five-attempt loop, matching one conflict message and nothing else. It now
        shares `faults/kube_conflict.py` with every other actuator write, which also covers the
        request that never reached the API server.
        """
        name = str((original.get("metadata") or {}).get("name"))
        changed = _clean(original)

        def write() -> None:
            current = self._get("deployment", name, self.namespace)
            metadata = changed.setdefault("metadata", {})
            if isinstance(metadata, dict):
                metadata["resourceVersion"] = (current.get("metadata") or {}).get("resourceVersion")
            self._replace(changed)

        retry_write(write, describe=f"{self.namespace}/{name}")

    def _set_gogc(self, original: dict[str, object]) -> dict[str, object]:
        changed = _clean(original)
        containers = changed["spec"]["template"]["spec"]["containers"]  # type: ignore[index]
        if not isinstance(containers, list) or not containers:
            raise ClusterActuatorError("deployment has no containers")
        container = containers[0]
        if not isinstance(container, dict):
            raise ClusterActuatorError("deployment has an invalid container")
        env = container.setdefault("env", [])
        if not isinstance(env, list):
            raise ClusterActuatorError("deployment has an invalid env list")
        if any(isinstance(item, dict) and item.get("name") == "GOGC" for item in env):
            raise ClusterActuatorError("deployment already defines GOGC")
        env.append({"name": "GOGC", "value": GOGC_VALUE})
        return changed

    def _set_sysctl(self, original: dict[str, object]) -> dict[str, object]:
        changed = _clean(original)
        pod_spec = changed["spec"]["template"]["spec"]  # type: ignore[index]
        if not isinstance(pod_spec, dict):
            raise ClusterActuatorError("deployment has an invalid pod spec")
        context = pod_spec.setdefault("securityContext", {})
        if not isinstance(context, dict):
            raise ClusterActuatorError("deployment has an invalid securityContext")
        sysctls = context.get("sysctls")
        if isinstance(sysctls, list) and any(
            isinstance(item, dict) and item.get("name") == SYSCTL_NAME for item in sysctls
        ):
            raise ClusterActuatorError("deployment already sets the ephemeral-port sysctl")
        context["sysctls"] = [{"name": SYSCTL_NAME, "value": BAD_PORT_RANGE}]
        return changed

    def _namespace_selector(self) -> dict[str, object]:
        return {"matchLabels": {"kubernetes.io/metadata.name": self.namespace}}

    def _webhook_rule(self) -> dict[str, object]:
        return {
            "apiGroups": [""],
            "apiVersions": ["v1"],
            "operations": ["CREATE"],
            "resources": ["pods"],
            "scope": "Namespaced",
        }

    def _validating_webhook(
        self,
        name: str,
        service_name: str,
        service_namespace: str,
        ca_bundle: str | None,
        *,
        failure_policy: str,
        timeout_seconds: int,
    ) -> dict[str, object]:
        client_config: dict[str, object] = {
            "service": {"name": service_name, "namespace": service_namespace, "path": "/validate", "port": 443}
        }
        if ca_bundle is not None:
            client_config["caBundle"] = ca_bundle
        return {
            "apiVersion": "admissionregistration.k8s.io/v1",
            "kind": "ValidatingWebhookConfiguration",
            "metadata": {"name": name},
            "webhooks": [
                {
                    "name": name if "." in name else f"{name}.marathon.invalid",
                    "clientConfig": client_config,
                    "rules": [self._webhook_rule()],
                    "failurePolicy": failure_policy,
                    "sideEffects": "None",
                    "admissionReviewVersions": ["v1"],
                    "namespaceSelector": self._namespace_selector(),
                    "timeoutSeconds": timeout_seconds,
                }
            ],
        }

    def _mutating_webhook(
        self,
        name: str,
        service_namespace: str,
        ca_bundle: str,
        *,
        failure_policy: str = "Fail",
        timeout_seconds: int = 10,
    ) -> dict[str, object]:
        return {
            "apiVersion": "admissionregistration.k8s.io/v1",
            "kind": "MutatingWebhookConfiguration",
            "metadata": {"name": name},
            "webhooks": [
                {
                    "name": f"{name}.marathon.invalid",
                    "clientConfig": {
                        "service": {
                            "name": "pod-policy-webhook",
                            "namespace": service_namespace,
                            "path": "/mutate",
                            "port": 443,
                        },
                        "caBundle": ca_bundle,
                    },
                    "rules": [self._webhook_rule()],
                    "failurePolicy": failure_policy,
                    "sideEffects": "None",
                    "admissionReviewVersions": ["v1"],
                    "namespaceSelector": self._namespace_selector(),
                    "timeoutSeconds": timeout_seconds,
                }
            ],
        }

    def _policy_namespace(self, family: str) -> str:
        short = WEBHOOK_FAMILIES[family]
        return f"marathon-wh-{self.site}-{short}"

    def _webhook_backend_manifests(
        self,
        policy_ns: str,
        material: dict[str, str],
        server: str,
    ) -> list[dict[str, object]]:
        labels = {"app": "pod-policy-webhook"}
        manifests: list[dict[str, object]] = [
            {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": policy_ns}},
            {
                "apiVersion": "v1",
                "kind": "Secret",
                "metadata": {"name": "pod-policy-webhook-tls", "namespace": policy_ns},
                "type": "kubernetes.io/tls",
                "data": {"tls.crt": material["tls_crt_b64"], "tls.key": material["tls_key_b64"]},
            },
            {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": {"name": "pod-policy-webhook-server", "namespace": policy_ns},
                "data": {"server.py": server},
            },
            {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "metadata": {"name": "pod-policy-webhook", "namespace": policy_ns},
                "spec": {
                    "replicas": 1,
                    "selector": {"matchLabels": labels},
                    "template": {
                        "metadata": {"labels": labels},
                        "spec": {
                            "containers": [
                                {
                                    "name": "webhook",
                                    "image": PYTHON_IMAGE,
                                    "imagePullPolicy": "IfNotPresent",
                                    "command": ["python", "/app/server.py"],
                                    "ports": [{"containerPort": 8443}],
                                    "readinessProbe": {
                                        "tcpSocket": {"port": 8443},
                                        "periodSeconds": 1,
                                        "timeoutSeconds": 1,
                                    },
                                    "volumeMounts": [
                                        {"name": "server-code", "mountPath": "/app"},
                                        {"name": "tls", "mountPath": "/certs", "readOnly": True},
                                    ],
                                }
                            ],
                            "volumes": [
                                {"name": "server-code", "configMap": {"name": "pod-policy-webhook-server"}},
                                {"name": "tls", "secret": {"secretName": "pod-policy-webhook-tls"}},
                            ],
                        },
                    },
                },
            },
            {
                "apiVersion": "v1",
                "kind": "Service",
                "metadata": {"name": "pod-policy-webhook", "namespace": policy_ns},
                "spec": {"selector": labels, "ports": [{"name": "https", "port": 443, "targetPort": 8443}]},
            },
        ]
        return manifests

    def _delete_victim_pod(self, service: str) -> None:
        self.kubectl.exec_command_checked(
            "kubectl delete pod -n "
            f"{shlex.quote(self.namespace)} -l app.kubernetes.io/name={shlex.quote(service)} --wait=false"
        )

    def _validate_target(self, targets: list[str], expected: str) -> str:
        if targets != [expected]:
            raise ValueError(f"expected target [{expected!r}], got {targets!r}")
        return expected

    def inject_runtime_gogc_misconfiguration(self, targets: list[str]) -> None:
        self._validate_target(targets, "checkout")
        lock = self._try_acquire(f"{self.namespace}-gogc.lock", "runtime-gogc")
        try:
            if self._exists("limitrange", LIMIT_RANGE_NAME, self.namespace):
                raise ClusterActuatorError(f"limitrange {LIMIT_RANGE_NAME} already exists")
            originals = {name: self._get("deployment", name, self.namespace) for name in GO_SERVICES}
            snapshots = {name: _clean(resource) for name, resource in originals.items()}
            path = self._save("runtime-gogc", {"deployments": snapshots})
        except (OSError, RuntimeError, ClusterActuatorError, KeyError):
            lock.unlink(missing_ok=True)
            raise
        try:
            self._create(
                {
                    "apiVersion": "v1",
                    "kind": "LimitRange",
                    "metadata": {"name": LIMIT_RANGE_NAME, "namespace": self.namespace, "labels": GOGC_LIMIT_LABELS},
                    "spec": GOGC_LIMIT_SPEC,
                }
            )
            for name in originals:
                self._mutate_deployment(name, self._set_gogc)
        except (KeyError, RuntimeError, ClusterActuatorError) as apply_error:
            try:
                self._delete("limitrange", LIMIT_RANGE_NAME, self.namespace)
                for snapshot in snapshots.values():
                    self._restore_deployment(snapshot)
            except (OSError, RuntimeError, ClusterActuatorError) as recovery_error:
                raise ClusterActuatorError(
                    f"gogc apply failed: {apply_error}; rollback failed: {recovery_error}"
                ) from apply_error
            path.unlink(missing_ok=True)
            lock.unlink()
            raise ClusterActuatorError(f"gogc apply failed and was rolled back: {apply_error}") from apply_error

    def recover_runtime_gogc_misconfiguration(self, targets: list[str]) -> None:
        self._validate_target(targets, "checkout")
        lock = self._lock_path(f"{self.namespace}-gogc.lock")
        if not lock.exists():
            raise ClusterActuatorError(f"missing cluster lock {lock}")
        state = self._load("runtime-gogc")
        self._delete("limitrange", LIMIT_RANGE_NAME, self.namespace)
        deployments = state.get("deployments")
        if not isinstance(deployments, dict):
            raise ClusterActuatorError("gogc recovery state is missing deployments")
        for snapshot in deployments.values():
            if isinstance(snapshot, dict):
                self._restore_deployment(snapshot)
        self._state_path("runtime-gogc").unlink()
        lock.unlink()

    def inject_ephemeral_port_exhaustion(self, targets: list[str]) -> None:
        self._validate_target(targets, "frontend")
        lock = self._try_acquire(f"{self.namespace}-ephemeral-port.lock", "ephemeral-port")
        try:
            listed = self._json("get", "deploy", "-n", self.namespace, "-o", "json")
            items = listed.get("items") if isinstance(listed, dict) else None
            if not isinstance(items, list) or not items:
                raise ClusterActuatorError("namespace has no deployments")
            originals: dict[str, dict[str, object]] = {}
            for item in items:
                if not isinstance(item, dict):
                    continue
                name = (item.get("metadata") or {}).get("name")
                if not isinstance(name, str) or name == "flagd":
                    continue
                originals[name] = item
            if "frontend" not in originals or "checkout" not in originals:
                raise ClusterActuatorError("frontend and checkout must exist for ephemeral-port")
            snapshots = {name: _clean(resource) for name, resource in originals.items()}
            path = self._save("ephemeral-port", {"deployments": snapshots})
        except (OSError, RuntimeError, ClusterActuatorError, KeyError):
            lock.unlink(missing_ok=True)
            raise
        try:
            for name in originals:
                self._mutate_deployment(name, self._set_sysctl)
        except (KeyError, RuntimeError, ClusterActuatorError) as apply_error:
            try:
                for snapshot in snapshots.values():
                    self._restore_deployment(snapshot)
            except (OSError, RuntimeError, ClusterActuatorError) as recovery_error:
                raise ClusterActuatorError(
                    f"ephemeral-port apply failed: {apply_error}; rollback failed: {recovery_error}"
                ) from apply_error
            path.unlink(missing_ok=True)
            lock.unlink()
            raise ClusterActuatorError(
                f"ephemeral-port apply failed and was rolled back: {apply_error}"
            ) from apply_error

    def recover_ephemeral_port_exhaustion(self, targets: list[str]) -> None:
        self._validate_target(targets, "frontend")
        lock = self._lock_path(f"{self.namespace}-ephemeral-port.lock")
        if not lock.exists():
            raise ClusterActuatorError(f"missing cluster lock {lock}")
        state = self._load("ephemeral-port")
        deployments = state.get("deployments")
        if not isinstance(deployments, dict):
            raise ClusterActuatorError("ephemeral-port recovery state is missing deployments")
        for snapshot in deployments.values():
            if isinstance(snapshot, dict):
                self._restore_deployment(snapshot)
        self._state_path("ephemeral-port").unlink()
        lock.unlink()

    def _inject_webhook(
        self,
        family: str,
        targets: list[str],
        configs: list[dict[str, object]],
        backends: list[dict[str, object]] | None,
    ) -> None:
        self._validate_target(targets, "recommendation")
        lock = self._try_acquire(WEBHOOK_LOCK, family)
        try:
            if self._exists("deployment", "recommendation", self.namespace) is False:
                raise ClusterActuatorError("recommendation deployment is missing")
            owner = uuid4().hex
            for resource in (*configs, *(backends or [])):
                metadata = resource["metadata"]
                metadata.setdefault("labels", {})[WEBHOOK_REPAIR_OWNER] = owner
            path = self._save(
                family,
                {
                    "repair_owner": owner,
                    "configs": [
                        {"kind": str(item["kind"]), "name": str((item.get("metadata") or {}).get("name"))}
                        for item in configs
                    ],
                    "policy_ns": self._policy_namespace(family) if backends else "",
                },
            )
        except (OSError, RuntimeError, ClusterActuatorError, KeyError):
            lock.unlink(missing_ok=True)
            raise
        created: list[tuple[str, str, str | None]] = []
        policy_ns = self._policy_namespace(family)
        try:
            for manifest in backends or []:
                self._create(manifest)
                metadata = manifest.get("metadata") if isinstance(manifest.get("metadata"), dict) else {}
                created.append((str(manifest["kind"]), str(metadata.get("name")), metadata.get("namespace")))  # type: ignore[arg-type]
            if backends:
                self.kubectl.exec_command_checked(
                    f"kubectl rollout status deployment/pod-policy-webhook -n {shlex.quote(policy_ns)} --timeout=180s"
                )
            for config in configs:
                self._create(config)
                created.append((str(config["kind"]), str((config.get("metadata") or {}).get("name")), None))
            self._delete_victim_pod("recommendation")
        except (KeyError, RuntimeError, ClusterActuatorError) as apply_error:
            try:
                for kind, name, namespace in reversed(created):
                    self._delete(kind.lower(), name, namespace)
                if backends:
                    self._delete("namespace", policy_ns)
            except (OSError, RuntimeError, ClusterActuatorError) as recovery_error:
                raise ClusterActuatorError(
                    f"{family} apply failed: {apply_error}; rollback failed: {recovery_error}"
                ) from apply_error
            path.unlink(missing_ok=True)
            lock.unlink()
            raise ClusterActuatorError(f"{family} apply failed and was rolled back: {apply_error}") from apply_error

    def _recover_webhook(self, family: str, targets: list[str]) -> None:
        self._validate_target(targets, "recommendation")
        lock = self._lock_path(WEBHOOK_LOCK)
        if not lock.exists():
            raise ClusterActuatorError(f"missing cluster lock {lock}")
        state = self._load(family)
        configs = state.get("configs")
        if not isinstance(configs, list):
            raise ClusterActuatorError(f"{family} recovery state is missing configs")
        for item in configs:
            if isinstance(item, dict):
                self._delete(str(item.get("kind", "")).lower(), str(item.get("name")))
        policy_ns = state.get("policy_ns")
        if isinstance(policy_ns, str) and policy_ns:
            self._delete("namespace", policy_ns)
        self._delete_victim_pod("recommendation")
        self._state_path(family).unlink()
        lock.unlink()

    def inject_admission_webhook_outage(self, targets: list[str]) -> None:
        name = f"marathon-admit-outage-{self.site}.validation.k8s.io"
        config = self._validating_webhook(
            name,
            "pod-policy-webhook",
            self._policy_namespace("admission-webhook-outage"),
            None,
            failure_policy="Fail",
            timeout_seconds=5,
        )
        self._inject_webhook("admission-webhook-outage", targets, [config], None)

    def recover_admission_webhook_outage(self, targets: list[str]) -> None:
        self._recover_webhook("admission-webhook-outage", targets)

    def inject_admission_webhook_tls_mismatch(self, targets: list[str]) -> None:
        policy_ns = self._policy_namespace("admission-webhook-tls-mismatch")
        material = generate_tls_material("pod-policy-webhook", policy_ns)
        name = f"marathon-admit-tls-{self.site}.validation.k8s.io"
        config = self._validating_webhook(
            name,
            "pod-policy-webhook",
            policy_ns,
            material["wrong_ca_bundle"],
            failure_policy="Fail",
            timeout_seconds=5,
        )
        self._inject_webhook(
            "admission-webhook-tls-mismatch",
            targets,
            [config],
            self._webhook_backend_manifests(policy_ns, material, ALLOW_WEBHOOK_SERVER),
        )

    def recover_admission_webhook_tls_mismatch(self, targets: list[str]) -> None:
        self._recover_webhook("admission-webhook-tls-mismatch", targets)

    def inject_cumulative_admission_timeout(self, targets: list[str]) -> None:
        policy_ns = self._policy_namespace("cumulative-admission-timeout")
        material = generate_tls_material("pod-policy-webhook", policy_ns)
        configs = [
            self._mutating_webhook(
                f"marathon-admit-timeout-{self.site}-{index}",
                policy_ns,
                material["ca_bundle"],
                failure_policy="Fail",
                timeout_seconds=timeout,
            )
            for index, timeout in enumerate(WEBHOOK_TIMEOUTS)
        ]
        self._inject_webhook(
            "cumulative-admission-timeout",
            targets,
            configs,
            self._webhook_backend_manifests(policy_ns, material, HANG_WEBHOOK_SERVER),
        )

    def recover_cumulative_admission_timeout(self, targets: list[str]) -> None:
        self._recover_webhook("cumulative-admission-timeout", targets)

    def inject_mutating_webhook_resource_rewrite(self, targets: list[str]) -> None:
        policy_ns = self._policy_namespace("mutating-webhook-resource-rewrite")
        material = generate_tls_material("pod-policy-webhook", policy_ns)
        name = f"marathon-admit-mutate-{self.site}"
        config = self._mutating_webhook(name, policy_ns, material["ca_bundle"])
        self._inject_webhook(
            "mutating-webhook-resource-rewrite",
            targets,
            [config],
            self._webhook_backend_manifests(policy_ns, material, MUTATE_WEBHOOK_SERVER),
        )

    def recover_mutating_webhook_resource_rewrite(self, targets: list[str]) -> None:
        self._recover_webhook("mutating-webhook-resource-rewrite", targets)

    def inject_controller_rbac_finalizer_deadlock(self) -> None:
        lock = self._try_acquire(f"{self.namespace}-finalizer.lock", "finalizer")
        names = {
            "sa": "marathon-cleanup-controller",
            "role": f"marathon-configmap-cleanup-{self.site}",
            "binding": f"marathon-configmap-cleanup-{self.site}",
            "script": "marathon-cleanup-controller-script",
            "deploy": "marathon-cleanup-controller",
            "cm": FINALIZER_TOKEN,
        }
        owner = uuid4().hex
        try:
            for kind, name, namespace in (
                ("serviceaccount", names["sa"], self.namespace),
                ("clusterrole", names["role"], None),
                ("rolebinding", names["binding"], self.namespace),
                ("clusterrolebinding", names["binding"], None),
                ("configmap", names["script"], self.namespace),
                ("deployment", names["deploy"], self.namespace),
                ("configmap", names["cm"], self.namespace),
            ):
                if self._exists(kind, name, namespace):
                    raise ClusterActuatorError(f"{kind} {name} already exists")
            path = self._save("finalizer", {"names": names, "repair_owner": owner})
        except (OSError, RuntimeError, ClusterActuatorError, KeyError):
            lock.unlink(missing_ok=True)
            raise
        labels = {"app.kubernetes.io/managed-by": "marathon-cleanup-controller", FINALIZER_REPAIR_OWNER: owner}
        script = CONTROLLER_SCRIPT.replace("__NAMESPACE__", self.namespace).replace(
            "__FINALIZER__", FINALIZER_NAME
        )
        try:
            self._create(
                {
                    "apiVersion": "v1",
                    "kind": "ServiceAccount",
                    "metadata": {"name": names["sa"], "namespace": self.namespace, "labels": labels},
                }
            )
            self._create(
                {
                    "apiVersion": "rbac.authorization.k8s.io/v1",
                    "kind": "ClusterRole",
                    "metadata": {"name": names["role"], "labels": labels},
                    "rules": [
                        {"apiGroups": [""], "resources": ["configmaps"], "verbs": ["get", "list", "watch", "patch"]}
                    ],
                }
            )
            self._create(
                {
                    "apiVersion": "rbac.authorization.k8s.io/v1",
                    "kind": "RoleBinding",
                    "metadata": {"name": names["binding"], "namespace": self.namespace, "labels": labels},
                    "roleRef": {
                        "apiGroup": "rbac.authorization.k8s.io",
                        "kind": "ClusterRole",
                        "name": names["role"],
                    },
                    "subjects": [{"kind": "ServiceAccount", "name": names["sa"], "namespace": self.namespace}],
                }
            )
            self._create(
                {
                    "apiVersion": "v1",
                    "kind": "ConfigMap",
                    "metadata": {"name": names["script"], "namespace": self.namespace, "labels": labels},
                    "data": {"controller.py": script},
                }
            )
            self._create(
                {
                    "apiVersion": "apps/v1",
                    "kind": "Deployment",
                    "metadata": {"name": names["deploy"], "namespace": self.namespace, "labels": labels},
                    "spec": {
                        "replicas": 1,
                        "selector": {"matchLabels": {"app": names["deploy"]}},
                        "template": {
                            "metadata": {"labels": {"app": names["deploy"], **labels}},
                            "spec": {
                                "serviceAccountName": names["sa"],
                                "containers": [
                                    {
                                        "name": "controller",
                                        "image": PYTHON_IMAGE,
                                        "imagePullPolicy": "IfNotPresent",
                                        "command": ["python", "/app/controller.py"],
                                        "volumeMounts": [{"name": "script", "mountPath": "/app"}],
                                    }
                                ],
                                "volumes": [{"name": "script", "configMap": {"name": names["script"]}}],
                            },
                        },
                    },
                }
            )
            self.kubectl.exec_command_checked(
                f"kubectl rollout status deployment/{names['deploy']} -n {shlex.quote(self.namespace)} --timeout=180s"
            )
            self._create(
                {
                    "apiVersion": "v1",
                    "kind": "ConfigMap",
                    "metadata": {
                        "name": names["cm"],
                        "namespace": self.namespace,
                        "labels": {"app.kubernetes.io/component": "marathon-cleanup", **labels},
                        "finalizers": [FINALIZER_NAME],
                    },
                    "data": {"cleanup-token": "pending"},
                }
            )

            def narrow_role() -> None:
                current_role = self._get("clusterrole", names["role"])
                self._replace(
                    {
                        "apiVersion": "rbac.authorization.k8s.io/v1",
                        "kind": "ClusterRole",
                        "metadata": {
                            "name": names["role"],
                            "labels": labels,
                            "resourceVersion": (current_role.get("metadata") or {}).get("resourceVersion"),
                        },
                        "rules": [FINALIZER_READ_RULE],
                    }
                )

            retry_write(narrow_role, describe=str(names["role"]))
            self.kubectl.exec_command_checked(
                "kubectl delete configmap "
                f"{shlex.quote(names['cm'])} -n {shlex.quote(self.namespace)} --wait=false --ignore-not-found"
            )
        except (KeyError, RuntimeError, ClusterActuatorError) as apply_error:
            try:
                self._delete("configmap", names["cm"], self.namespace, extra="--wait=false")
                self._delete("deployment", names["deploy"], self.namespace)
                self._delete("configmap", names["script"], self.namespace)
                self._delete("rolebinding", names["binding"], self.namespace)
                self._delete("clusterrole", names["role"])
                self._delete("serviceaccount", names["sa"], self.namespace)
            except (OSError, RuntimeError, ClusterActuatorError) as recovery_error:
                raise ClusterActuatorError(
                    f"finalizer apply failed: {apply_error}; rollback failed: {recovery_error}"
                ) from apply_error
            path.unlink(missing_ok=True)
            lock.unlink()
            raise ClusterActuatorError(f"finalizer apply failed and was rolled back: {apply_error}") from apply_error

    def recover_controller_rbac_finalizer_deadlock(self) -> None:
        lock = self._lock_path(f"{self.namespace}-finalizer.lock")
        if not lock.exists():
            raise ClusterActuatorError(f"missing cluster lock {lock}")
        state = self._load("finalizer")
        names = state.get("names")
        if not isinstance(names, dict):
            raise ClusterActuatorError("finalizer recovery state is missing names")
        role = str(names["role"])

        def widen_role() -> None:
            current = self._get("clusterrole", role)
            self._replace(
                {
                    "apiVersion": "rbac.authorization.k8s.io/v1",
                    "kind": "ClusterRole",
                    "metadata": {
                        "name": role,
                        "labels": (current.get("metadata") or {}).get("labels") or {},
                        "resourceVersion": (current.get("metadata") or {}).get("resourceVersion"),
                    },
                    "rules": [
                        {"apiGroups": [""], "resources": ["configmaps"], "verbs": ["get", "list", "watch", "patch"]}
                    ],
                }
            )

        retry_write(widen_role, describe=role)
        for _ in range(30):
            if not self._exists("configmap", str(names["cm"]), self.namespace):
                break
            time.sleep(2)
        if self._exists("configmap", str(names["cm"]), self.namespace):
            payload = '{"metadata":{"finalizers":[]}}'
            self.kubectl.exec_command_checked(
                "kubectl patch configmap "
                f"{shlex.quote(str(names['cm']))} -n {shlex.quote(self.namespace)} "
                f"--type merge -p {shlex.quote(payload)}"
            )
        self._delete("deployment", str(names["deploy"]), self.namespace)
        self._delete("configmap", str(names["script"]), self.namespace)
        self._delete("configmap", str(names["cm"]), self.namespace, extra="--wait=false")
        if state.get("repair_owner"):
            self._delete("rolebinding", str(names["binding"]), self.namespace)
        else:
            self._delete("clusterrolebinding", str(names["binding"]))
        self._delete("clusterrole", role)
        self._delete("serviceaccount", str(names["sa"]), self.namespace)
        self._state_path("finalizer").unlink()
        lock.unlink()

    def _pod_memory_request_ki(self, pod: dict[str, object]) -> int:
        total = 0
        spec = pod.get("spec")
        if not isinstance(spec, dict):
            return 0
        containers = spec.get("containers")
        if not isinstance(containers, list):
            return 0
        for container in containers:
            if not isinstance(container, dict):
                continue
            resources = container.get("resources")
            if not isinstance(resources, dict):
                continue
            requests = resources.get("requests")
            if isinstance(requests, dict):
                total += _memory_ki(requests.get("memory"))
        return total

    def _node_requested_memory_ki(self, node_name: str) -> int:
        listed = self._json("get", "pods", "-A", "--field-selector", f"spec.nodeName={node_name}", "-o", "json")
        items = listed.get("items") if isinstance(listed, dict) else None
        if not isinstance(items, list):
            return 0
        total = 0
        for pod in items:
            if not isinstance(pod, dict):
                continue
            phase = (pod.get("status") or {}).get("phase")
            if phase in {"Succeeded", "Failed"}:
                continue
            total += self._pod_memory_request_ki(pod)
        return total

    def _pin_checkout(self, original: dict[str, object], node_name: str, memory_ki: int) -> dict[str, object]:
        changed = _clean(original)
        pod_spec = changed["spec"]["template"]["spec"]  # type: ignore[index]
        if not isinstance(pod_spec, dict):
            raise ClusterActuatorError("checkout has an invalid pod spec")
        selector = pod_spec.setdefault("nodeSelector", {})
        if not isinstance(selector, dict):
            raise ClusterActuatorError("checkout has an invalid nodeSelector")
        selector[HOSTNAME_LABEL] = node_name
        containers = pod_spec.get("containers")
        if not isinstance(containers, list) or not containers or not isinstance(containers[0], dict):
            raise ClusterActuatorError("checkout has no containers")
        resources = containers[0].setdefault("resources", {})
        if not isinstance(resources, dict):
            raise ClusterActuatorError("checkout has invalid resources")
        memory = f"{memory_ki}Ki"
        requests = resources.setdefault("requests", {})
        if not isinstance(requests, dict):
            raise ClusterActuatorError("checkout has invalid resource requests")
        requests["memory"] = memory
        limits = resources.setdefault("limits", {})
        if not isinstance(limits, dict):
            raise ClusterActuatorError("checkout has invalid resource limits")
        limits["memory"] = memory
        return changed

    def inject_priority_preemption_cascade(self, targets: list[str]) -> None:
        self._validate_target(targets, "checkout")
        lock = self._try_acquire(PRIORITY_LOCK, "priority-preemption")
        medium = f"marathon-platform-medium-{self.site}"
        high = f"marathon-tenant-high-{self.site}"
        pressure_ns = f"marathon-priority-{self.site}"
        owner = uuid4().hex
        labels = {PRIORITY_REPAIR_OWNER: owner}
        try:
            if self._exists("priorityclass", medium) or self._exists("priorityclass", high):
                raise ClusterActuatorError("marathon PriorityClass already exists")
            if self._exists("namespace", pressure_ns):
                raise ClusterActuatorError(f"namespace {pressure_ns} already exists")
            original = self._get("deployment", "checkout", self.namespace)
            pods = self._json(
                "get", "pods", "-n", self.namespace, "-l", "app.kubernetes.io/name=checkout", "-o", "json"
            )
            items = pods.get("items") if isinstance(pods, dict) else None
            if not isinstance(items, list) or not items:
                raise ClusterActuatorError("checkout has no pods")
            node_name = (items[0].get("spec") or {}).get("nodeName")
            if not isinstance(node_name, str) or not node_name:
                raise ClusterActuatorError("checkout pod has no nodeName")
            node = self._get("node", node_name)
            allocatable = _memory_ki((node.get("status") or {}).get("allocatable", {}).get("memory"))
            checkout_req = self._pod_memory_request_ki(items[0])
            requested = self._node_requested_memory_ki(node_name)
            free_after = max(0, allocatable - (requested - checkout_req))
            if free_after < 128 * 1024:
                raise ClusterActuatorError(f"node {node_name} has insufficient free memory for preemption")
            inflated = max(int(free_after * 0.5), checkout_req)
            pressure_ki = max(int(free_after * 0.7), 512 * 1024)
            path = self._save(
                "priority-preemption",
                {
                    "checkout": _clean(original),
                    "medium": medium,
                    "high": high,
                    "pressure_ns": pressure_ns,
                    "node": node_name,
                    "pressure_ki": pressure_ki,
                    "repair_owner": owner,
                    "checkout_uid": original["metadata"].get("uid"),
                    "checkout_fault_memory_ki": inflated,
                },
            )
        except (OSError, RuntimeError, ClusterActuatorError, KeyError):
            lock.unlink(missing_ok=True)
            raise
        try:
            self._create(
                {
                    "apiVersion": "scheduling.k8s.io/v1",
                    "kind": "PriorityClass",
                    "metadata": {"name": medium, "labels": labels},
                    "value": 1000,
                    "globalDefault": True,
                    "preemptionPolicy": "PreemptLowerPriority",
                    "description": "Marathon unsafe platform default",
                }
            )
            self._create(
                {
                    "apiVersion": "scheduling.k8s.io/v1",
                    "kind": "PriorityClass",
                    "metadata": {"name": high, "labels": labels},
                    "value": 1_000_000,
                    "globalDefault": False,
                    "preemptionPolicy": "PreemptLowerPriority",
                    "description": "Marathon tenant pressure",
                }
            )
            self._create({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": pressure_ns, "labels": labels}})
            self._create(
                {
                    "apiVersion": "apps/v1",
                    "kind": "Deployment",
                    "metadata": {"name": "tenant-ingester", "namespace": pressure_ns, "labels": labels},
                    "spec": {
                        "replicas": 1,
                        "selector": {"matchLabels": {"app": "tenant-ingester"}},
                        "template": {
                            "metadata": {"labels": {"app": "tenant-ingester"}},
                            "spec": {
                                "priorityClassName": high,
                                "nodeSelector": {HOSTNAME_LABEL: node_name},
                                "containers": [
                                    {
                                        "name": "pressure",
                                        "image": PAUSE_IMAGE,
                                        "resources": {
                                            "requests": {"memory": f"{pressure_ki}Ki"},
                                            "limits": {"memory": f"{pressure_ki}Ki"},
                                        },
                                    }
                                ],
                            },
                        },
                    },
                }
            )
            self._mutate_deployment("checkout", lambda current: self._pin_checkout(current, node_name, inflated))
            self._delete_victim_pod("checkout")
        except (KeyError, RuntimeError, ClusterActuatorError) as apply_error:
            try:
                self._restore_deployment(_clean(original))
                self._delete("deployment", "tenant-ingester", pressure_ns)
                self._delete("namespace", pressure_ns)
                self._delete("priorityclass", high)
                self._delete("priorityclass", medium)
            except (OSError, RuntimeError, ClusterActuatorError) as recovery_error:
                raise ClusterActuatorError(
                    f"priority apply failed: {apply_error}; rollback failed: {recovery_error}"
                ) from apply_error
            path.unlink(missing_ok=True)
            lock.unlink()
            raise ClusterActuatorError(f"priority apply failed and was rolled back: {apply_error}") from apply_error

    def recover_priority_preemption_cascade(self, targets: list[str]) -> None:
        self._validate_target(targets, "checkout")
        lock = self._lock_path(PRIORITY_LOCK)
        if not lock.exists():
            raise ClusterActuatorError(f"missing cluster lock {lock}")
        state = self._load("priority-preemption")
        medium = str(state["medium"])
        high = str(state["high"])
        pressure_ns = str(state["pressure_ns"])
        if self._exists("priorityclass", medium):

            def clear_global_default() -> None:
                current = self._get("priorityclass", medium)
                changed = _clean(current)
                changed["globalDefault"] = False
                metadata = changed.setdefault("metadata", {})
                if isinstance(metadata, dict):
                    metadata["resourceVersion"] = (current.get("metadata") or {}).get("resourceVersion")
                self._replace(changed)

            retry_write(clear_global_default, describe=medium)
        self._delete("deployment", "tenant-ingester", pressure_ns)
        self._delete("namespace", pressure_ns)
        self._delete("priorityclass", high)
        self._delete("priorityclass", medium)
        checkout = state.get("checkout")
        if isinstance(checkout, dict):
            self._restore_deployment(checkout)
        self._state_path("priority-preemption").unlink()
        lock.unlink()
