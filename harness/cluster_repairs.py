"""Restore bounded cluster settings under a server-owned benchmark fault lease."""

import json
import time
from pathlib import Path
from tempfile import NamedTemporaryFile

from faults import cluster_actuators as cluster
from faults import complex_actuators as complex_faults
from faults import service_actuators as service
from faults.complex_actuators import ValkeyAuthFaultInjector
from faults.kube_conflict import retry_write
from harness.astro_repairs import AstroRepairs, job_suspended, job_terminated
from harness.errors import EpisodeError
from harness.repair_requests import (
    AdmissionPolicyChanges,
    CleanupControllerChanges,
    ClusterDNSChanges,
    PriorityChanges,
    TolerationChanges,
    ValkeyAuthChanges,
    ValkeyKeysChanges,
    WebhookChanges,
)

RECOMMENDATION = "deployment/recommendation"
WEBHOOK_GROUP = "/apis/admissionregistration.k8s.io/v1"
WEBHOOK_KINDS = {
    "MutatingWebhookConfiguration": "mutatingwebhookconfigurations",
    "ValidatingWebhookConfiguration": "validatingwebhookconfigurations",
}


def _read(path: Path) -> dict:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError("no trusted recovery record for this operation") from error
    if not isinstance(record, dict):
        raise ValueError("invalid recovery record")
    return record


def _owns_lock(path: Path, expected: str) -> bool:
    try:
        return path.read_text(encoding="utf-8").strip() == expected
    except FileNotFoundError:
        return False


class ClusterRepairs(AstroRepairs):
    def _list(self, kind: str, selector: str) -> list[dict]:
        document = json.loads(self.kubectl(("get", kind, "-l", selector, "-o", "json")))
        return document["items"]

    def observe_scheduling(self, *, priority: bool = False) -> dict:
        deployment = "checkout" if priority else "recommendation"
        peer = f"astronomy-shop-{'b' if self.site == 'a' else 'a'}"

        def settings(namespace: str) -> dict:
            resource = self.get(f"deployment/{deployment}", namespace)
            if not resource:
                return {}
            spec = resource["spec"]
            pod = spec["template"]["spec"]
            return {
                "namespace": namespace,
                "deployment": deployment,
                "strategy": spec["strategy"],
                "tolerations": pod.get("tolerations"),
                "node_selector": pod.get("nodeSelector"),
                "resources": {container["name"]: container.get("resources", {}) for container in pod["containers"]},
                "ready_replicas": resource["status"].get("readyReplicas", 0),
                "replicas": spec.get("replicas", 1),
            }

        evidence = {"deployment": settings(self.namespace), "peer_deployment": settings(peer)}
        if priority:
            selector = cluster.PRIORITY_REPAIR_OWNER
            evidence["priority_classes"] = [
                {"name": item["metadata"]["name"], "value": item["value"], "global_default": item.get("globalDefault")}
                for item in self._list("priorityclasses", selector)
                if item["metadata"]["name"].endswith(f"-{self.site}")
            ]
            pressure = f"marathon-priority-{self.site}"
            workload = self.get("deployment/tenant-ingester", pressure)
            if workload:
                evidence["pressure_workload"] = {
                    "namespace": pressure,
                    "name": workload["metadata"]["name"],
                    "priority_class": workload["spec"]["template"]["spec"].get("priorityClassName"),
                }
        else:
            evidence["nodes"] = [
                {"name": item["metadata"]["name"], "taints": item["spec"].get("taints", [])}
                for item in self._list("nodes", f"{service.ZONE_LABEL}=z-{self.site}")
                if not any(
                    f"node-role.kubernetes.io/{role}" in item["metadata"].get("labels", {})
                    for role in ("master", "control-plane")
                )
            ]
        return evidence

    def observe_admission(self) -> dict:
        configurations = []
        for kind, collection in WEBHOOK_KINDS.items():
            for item in self._list(collection, cluster.WEBHOOK_REPAIR_OWNER):
                for webhook in item.get("webhooks", []):
                    if webhook.get("namespaceSelector") != {
                        "matchLabels": {"kubernetes.io/metadata.name": self.namespace}
                    }:
                        continue
                    backend = webhook.get("clientConfig", {}).get("service", {})
                    namespace = backend.get("namespace")
                    configurations.append({
                        "kind": kind,
                        "name": item["metadata"]["name"],
                        "webhook_name": webhook.get("name"),
                        "service": backend,
                        "backend_namespace_exists": bool(namespace and self.get(f"namespace/{namespace}")),
                        "failure_policy": webhook.get("failurePolicy"),
                        "timeout_seconds": webhook.get("timeoutSeconds"),
                    })
        return {"configurations": configurations}

    def observe_admission_policy(self) -> dict:
        def policy(namespace: str) -> dict:
            resource = self.get(f"namespace/{namespace}")
            if not resource:
                return {}
            labels = resource["metadata"].get("labels", {})
            return {key: labels.get(key) for key in (service.PSA_ENFORCE_LABEL, service.PSA_ENFORCE_VERSION_LABEL)}

        peer = f"astronomy-shop-{'b' if self.site == 'a' else 'a'}"
        return {"namespace": self.namespace, "labels": policy(self.namespace), "peer": peer, "peer_labels": policy(peer)}

    def observe_cleanup_controller(self) -> dict:
        name = f"marathon-configmap-cleanup-{self.site}"
        binding = self.get(f"rolebinding/{name}", self.namespace)
        role = self.get(f"clusterrole/{name}")
        token = self.get(f"configmap/{cluster.FINALIZER_TOKEN}", self.namespace)
        metadata = token.get("metadata", {})
        return {
            "role_binding": binding.get("roleRef"),
            "subjects": binding.get("subjects", []),
            "rules": role.get("rules", []),
            "configmap": metadata.get("name"),
            "deletion_timestamp": metadata.get("deletionTimestamp"),
            "finalizers": metadata.get("finalizers", []),
        }

    def observe_valkey_owner(self) -> dict:
        namespace = complex_faults.APP_TO_STATE_NAMESPACE[self.namespace]
        pod = self.get("pod/valkey-owner-0", namespace)
        return {
            "namespace": namespace,
            "pod": pod.get("metadata", {}).get("name"),
            "phase": pod.get("status", {}).get("phase"),
        }

    def observe_valkey_writer(self) -> dict:
        job = self.get(f"job/{complex_faults.VALKEY_FLOOD_JOB}", self.namespace)
        if not job or job["metadata"].get("labels", {}).get("benchmark") != "sre-marathon":
            return {"job": None}
        spec = job["spec"]
        writer = next(
            (item for item in spec["template"]["spec"]["containers"] if item["name"] == "valkey"), {}
        )
        return {
            "job": job["metadata"]["name"],
            "command": writer.get("command"),
            "suspended": spec.get("suspend", False),
            "active_pods": job.get("status", {}).get("active", 0),
        }

    def restore_managed_toleration(self, changes: TolerationChanges) -> dict:
        family = "missing-toleration"
        prefix = f"{self.namespace}-recommendation"
        if not _owns_lock(service.STATE_DIR / f"{prefix}-deployment.lock", family):
            raise ValueError("no managed scheduling fault belongs to this site")
        state = _read(service.STATE_DIR / f"{prefix}-{family}.json")
        workers = state["node_uids"]
        original = state["deployment"]
        expected_uid = state["deployment_uid"]
        if not expected_uid or set(workers) != set(state["nodes"]) or len(workers) != 2 or not all(workers.values()):
            raise ValueError("invalid managed scheduling state")
        if (
            changes.deployment != "recommendation"
            or set(changes.nodes) != set(workers)
            or changes.taint != service.MISSING_TOLERATION_TAINT
            or changes.strategy != original["spec"]["strategy"]
            or changes.tolerations != original["spec"]["template"]["spec"].get("tolerations")
        ):
            raise ValueError("proposed scheduling changes do not match the verified recovery scope")
        workload = f"deployment/{changes.deployment}"
        strategy, tolerations = changes.strategy, changes.tolerations

        def restore_workload() -> bool:
            current = self.get(workload, self.namespace)
            if current.get("metadata", {}).get("uid") != expected_uid:
                raise ValueError("Recommendation Deployment identity changed")
            spec = current["spec"]
            current_tolerations = spec["template"]["spec"].get("tolerations")
            if spec["strategy"] == strategy and current_tolerations == tolerations:
                return False
            if spec["strategy"] not in (strategy, service.IN_PLACE_ROLLING_UPDATE) or current_tolerations not in (
                tolerations, [service.DUMMY_TOLERATION],
            ):
                raise ValueError("Recommendation has scheduling changes outside the managed fault")
            self.patch(workload, self.namespace, current, {
                "spec": {"strategy": strategy, "template": {"spec": {"tolerations": tolerations}}},
            })
            return True

        def observed_node(name: str, uid: str) -> dict:
            current = self.get(f"node/{name}")
            metadata = current.get("metadata", {})
            labels = metadata.get("labels", {})
            if (
                metadata.get("uid") != uid
                or labels.get(service.ZONE_LABEL) != f"z-{self.site}"
                or any(f"node-role.kubernetes.io/{role}" in labels for role in ("master", "control-plane"))
            ):
                raise ValueError("managed taint target is no longer a worker in this site")
            taints = current["spec"].get("taints", [])
            matching = [t for t in taints if t.get("key") == changes.taint["key"]]
            if matching and matching != [changes.taint]:
                raise ValueError("worker has an unexpected taint under the managed key")
            return current

        for name in changes.nodes:
            observed_node(name, workers[name])
        workload_changed = retry_write(restore_workload, describe=workload)

        def remove_taint(name: str, uid: str) -> bool:
            current = observed_node(name, uid)
            taints = current["spec"].get("taints", [])
            if changes.taint not in taints:
                return False
            remaining = [t for t in taints if t != changes.taint]
            self.patch(f"node/{name}", "", current, {"spec": {"taints": remaining}})
            return True

        removed = sum(
            retry_write(lambda name=name: remove_taint(name, workers[name]), describe=f"node/{name}")
            for name in changes.nodes
        )
        self.wait(workload, self.namespace)
        return {"taints_removed": removed, "workload_changed": workload_changed}

    def restore_managed_priority(self, changes: PriorityChanges) -> dict:
        family = "priority-preemption"
        if not _owns_lock(cluster.STATE_DIR / cluster.PRIORITY_LOCK, f"{self.namespace}:{family}"):
            raise ValueError("no managed cluster scheduling recovery belongs to this site")
        state = _read(cluster.STATE_DIR / f"{self.namespace}-{family}.json")
        owner = state.get("repair_owner")
        expected_uid = state.get("checkout_uid")
        medium = f"marathon-platform-medium-{self.site}"
        high = f"marathon-tenant-high-{self.site}"
        pressure = f"marathon-priority-{self.site}"
        if (
            state.get("version") != 1 or state.get("namespace") != self.namespace or state.get("family") != family
            or not isinstance(owner, str) or not owner or not expected_uid
            or (state.get("medium"), state.get("high"), state.get("pressure_ns")) != (medium, high, pressure)
        ):
            raise ValueError("invalid managed PriorityClass ownership record")
        pod_baseline = state["checkout"]["spec"]["template"]["spec"]
        hostname = cluster.HOSTNAME_LABEL
        original_container = next(c for c in pod_baseline["containers"] if c["name"] == "checkout")
        requested_memory = {"requests": changes.memory_request, "limits": changes.memory_limit}
        if (
            changes.deployment != "checkout"
            or set(changes.priority_classes) != {medium, high}
            or changes.pressure_namespace != pressure
            or changes.pressure_deployment != "tenant-ingester"
            or changes.hostname != pod_baseline.get("nodeSelector", {}).get(hostname)
            or any(
                value != original_container.get("resources", {}).get(field, {}).get("memory")
                for field, value in requested_memory.items()
            )
        ):
            raise ValueError("proposed priority changes do not match the verified recovery scope")
        checkout = f"deployment/{changes.deployment}"
        pressure = changes.pressure_namespace
        original_host = changes.hostname

        def owned(resource: str, namespace: str = "") -> dict:
            current = self.get(resource, namespace)
            if current and current["metadata"].get("labels", {}).get(cluster.PRIORITY_REPAIR_OWNER) != owner:
                raise ValueError("priority resource no longer belongs to the active experiment")
            return current

        def restore_workload(*, apply: bool = True) -> bool:
            current = self.get(checkout, self.namespace)
            if current.get("metadata", {}).get("uid") != expected_uid:
                raise ValueError("Checkout Deployment identity changed")
            pod = current["spec"]["template"]["spec"]
            current_host = pod.get("nodeSelector", {}).get(hostname)
            if current_host not in (original_host, state["node"]):
                raise ValueError("Checkout node selector changed outside the managed fault")
            containers = pod["containers"]
            resources = next(c for c in containers if c["name"] == "checkout").setdefault("resources", {})
            changed = current_host != original_host
            for field, before in requested_memory.items():
                values = resources.get(field, {})
                now = values.get("memory")
                if now == before:
                    continue
                if cluster._memory_ki(now) != state["checkout_fault_memory_ki"]:
                    raise ValueError("Checkout memory changed outside the managed fault")
                if before is None:
                    values.pop("memory")
                else:
                    values["memory"] = before
                if not values:
                    resources.pop(field)
                changed = True
            if changed and apply:
                update = {"containers": containers}
                if current_host != original_host:
                    update["nodeSelector"] = {hostname: original_host}
                self.patch(checkout, self.namespace, current, {"spec": {"template": {"spec": update}}})
            return changed

        classes_api = "/apis/scheduling.k8s.io/v1/priorityclasses"
        namespace = f"namespace/{pressure}"
        # Check the whole repair scope before the first write.
        owned(f"priorityclass/{medium}")
        owned(f"priorityclass/{high}")
        owned(namespace)
        owned(f"deployment/{changes.pressure_deployment}", pressure)
        restore_workload(apply=False)

        def delete_owned(resource: str, path: str) -> bool:
            current = owned(resource)
            if not current or current["metadata"].get("deletionTimestamp"):
                return False
            self._delete_owned(path, current)
            return True

        default_removed = retry_write(
            lambda: delete_owned(f"priorityclass/{medium}", f"{classes_api}/{medium}"), describe=medium,
        )
        retry_write(lambda: delete_owned(namespace, f"/api/v1/namespaces/{pressure}"), describe=namespace)
        if owned(namespace):
            try:
                self.kubectl(("wait", "--for=delete", namespace, "--timeout=70s"))
            except (EpisodeError, RuntimeError):
                if owned(namespace):
                    raise
        retry_write(lambda: delete_owned(f"priorityclass/{high}", f"{classes_api}/{high}"), describe=high)
        workload_changed = retry_write(restore_workload, describe=checkout)
        self.wait(checkout, self.namespace)
        return {"default_removed": default_removed, "workload_changed": workload_changed}

    def restore_shared_valkey_auth(self, changes: ValkeyAuthChanges) -> dict:
        if changes.pod != "valkey-owner-0" or changes.authentication != "disabled":
            raise ValueError("proposed Valkey authentication does not match the verified recovery scope")
        return ValkeyAuthFaultInjector(self.namespace, self.kubectl).restore_managed()

    def clear_managed_valkey_keys(self, changes: ValkeyKeysChanges) -> dict:
        state = complex_faults.STATE_DIR / f"{self.namespace}-valkey-memory-exhaustion.json"
        name = changes.writer_job
        if (
            name != complex_faults.VALKEY_FLOOD_JOB
            or changes.service != "valkey-cart"
            or changes.key_prefix != complex_faults.VALKEY_FLOOD_PREFIX
            or changes.key_count != complex_faults.VALKEY_FLOOD_KEY_COUNT
        ):
            raise ValueError("requested Valkey key range does not match the verified recovery scope")
        if _read(state) != {"job": name}:
            raise ValueError("invalid managed Valkey memory recovery record")
        job = self.get(f"job/{name}", self.namespace)
        spec = job.get("spec", {})
        template = spec.get("template", {}).get("spec", {})
        if (
            job.get("metadata", {}).get("labels", {}).get("benchmark") != "sre-marathon"
            or template.get("restartPolicy") != "Never"
            or [c.get("name") for c in template.get("containers", [])] != ["valkey"]
            or not (job_suspended(job) or job_terminated(job))
        ):
            raise ValueError("stop the managed Valkey Job and wait for its Pods to exit first")
        pods = json.loads(self.kubectl(
            ("get", "pods", "-n", self.namespace, "-l", f"batch.kubernetes.io/job-name={name}", "-o", "json")
        ))
        if any(pod.get("status", {}).get("phase") not in {"Succeeded", "Failed"} for pod in pods["items"]):
            raise ValueError("the managed Valkey Job still has Pods that may write data")

        state_namespace = complex_faults.APP_TO_STATE_NAMESPACE[self.namespace]
        owner = "pod/valkey-owner-0"
        gateway = f"{changes.service}.{self.namespace}.svc.cluster.local"

        def cli(pod: str, *args: str) -> str:
            return self.kubectl(("exec", pod, "-n", state_namespace, "-c", "valkey", "--", "valkey-cli", "-e", "--raw", *args))

        def server_id(output: str) -> str:
            return next((line.removeprefix("run_id:").strip() for line in output.splitlines() if line.startswith("run_id:")), "")

        # Memory pressure can restart both containers and trigger a Sentinel failover.
        candidates = (owner, "pod/valkey-dr-0")
        deadline = time.monotonic() + 75
        backend = ""
        last_error = None
        while not backend and time.monotonic() < deadline:
            for pod in candidates:
                try:
                    active_id = server_id(cli(pod, "-h", gateway, "INFO", "server"))
                    local_id = server_id(cli(pod, "INFO", "server"))
                    if active_id and active_id == local_id and cli(pod, "ROLE").splitlines()[:1] == ["master"]:
                        backend = pod
                        break
                except (EpisodeError, RuntimeError) as error:
                    last_error = error
            if not backend:
                time.sleep(2)
        if not backend:
            raise ValueError("the site gateway did not settle on an owned Valkey primary") from last_error

        keys = tuple(f"{changes.key_prefix}{i}" for i in range(changes.key_count))
        current = self.get(f"job/{name}", self.namespace)
        if (
            current.get("metadata", {}).get("uid") != job["metadata"]["uid"]
            or not (job_suspended(current) or job_terminated(current))
            or _read(state) != {"job": name}
        ):
            raise ValueError("managed Valkey recovery changed while validating the backend")
        removed = int(cli(backend, "UNLINK", *keys))
        if int(cli(backend, "EXISTS", *keys)) != 0:
            raise RuntimeError("managed Valkey keys are still present")
        return {"keys_removed": removed, "keys_remaining": 0}

    def restore_cleanup_controller_access(self, changes: CleanupControllerChanges) -> dict:
        lock = cluster.STATE_DIR / f"{self.namespace}-finalizer.lock"
        if not _owns_lock(lock, f"{self.namespace}:finalizer"):
            raise ValueError("no managed cleanup-controller recovery belongs to this site")
        state = _read(cluster.STATE_DIR / f"{self.namespace}-finalizer.json")
        owner = state.get("repair_owner")
        if (
            state.get("version") != 1
            or state.get("namespace") != self.namespace
            or state.get("family") != "finalizer"
            or not isinstance(owner, str)
            or not owner
        ):
            raise ValueError("invalid cleanup-controller ownership record")

        def owned(resource: str, namespace: str = "") -> dict:
            current = self.get(resource, namespace)
            if current and current["metadata"].get("labels", {}).get(cluster.FINALIZER_REPAIR_OWNER) != owner:
                raise ValueError("cleanup-controller resource ownership changed")
            return current

        if (
            changes.cluster_role != f"marathon-configmap-cleanup-{self.site}"
            or changes.configmap != cluster.FINALIZER_TOKEN
            or changes.add_rule != {
                "apiGroups": [""], "resources": ["configmaps"],
                "resourceNames": [changes.configmap], "verbs": ["patch"],
            }
        ):
            raise ValueError("proposed RBAC rule does not match the verified recovery scope")
        role_name = changes.cluster_role
        role = f"clusterrole/{role_name}"
        token = f"configmap/{changes.configmap}"
        denied = [cluster.FINALIZER_READ_RULE]
        restored = [*denied, changes.add_rule]

        def restore() -> bool:
            binding = owned(f"rolebinding/{role_name}", self.namespace)
            if (
                binding.get("roleRef") != {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": role_name}
                or binding.get("subjects")
                != [{"kind": "ServiceAccount", "name": "marathon-cleanup-controller", "namespace": self.namespace}]
                or self.get(f"clusterrolebinding/{role_name}")
            ):
                raise ValueError("cleanup-controller binding is outside the approved scope")
            current = owned(role)
            rules = current.get("rules")
            if rules != denied and rules != restored:
                raise ValueError("cleanup-controller permissions changed outside the managed recovery")
            deleting = owned(token, self.namespace)
            if not deleting:
                if rules != restored:
                    raise ValueError("no managed cleanup token is awaiting reconciliation")
                return False
            metadata = deleting["metadata"]
            if not metadata.get("deletionTimestamp") or metadata.get("finalizers") != [cluster.FINALIZER_NAME]:
                raise ValueError("the managed ConfigMap is not blocked on the expected finalizer")
            if rules == restored:
                return False
            self.patch(role, "", current, {"rules": restored})
            return True

        changed = retry_write(restore, describe=role)
        try:
            self.kubectl(("wait", "--for=delete", token, "-n", self.namespace, "--timeout=40s"))
        except (EpisodeError, RuntimeError):
            if owned(token, self.namespace):
                raise
        return {"permissions_changed": changed, "configmap_deleted": True}

    def _delete_owned(self, path: str, current: dict) -> None:
        metadata = current["metadata"]
        body = {
            "apiVersion": "v1",
            "kind": "DeleteOptions",
            "preconditions": {name: metadata[name] for name in ("uid", "resourceVersion")},
        }
        with NamedTemporaryFile(mode="w", suffix=".json", encoding="utf-8") as file:
            json.dump(body, file)
            file.flush()
            self.kubectl(("delete", "--raw", path, "-f", file.name))

    def restore_managed_admission(self, changes: WebhookChanges) -> dict:
        lock = cluster.STATE_DIR / cluster.WEBHOOK_LOCK
        family = next(
            (name for name in cluster.WEBHOOK_FAMILIES if _owns_lock(lock, f"{self.namespace}:{name}")),
            None,
        )
        if family is None:
            raise ValueError("no managed admission recovery belongs to this site")
        state = _read(cluster.STATE_DIR / f"{self.namespace}-{family}.json")
        owner = state.get("repair_owner")
        if (
            state.get("version") != 1
            or state.get("namespace") != self.namespace
            or state.get("family") != family
            or not isinstance(owner, str)
            or not owner
        ):
            raise ValueError("invalid managed admission ownership record")
        short = cluster.WEBHOOK_FAMILIES[family]
        backend = f"marathon-wh-{self.site}-{short}"
        with_backend = short != "outage"
        if state.get("policy_ns") != (backend if with_backend else ""):
            raise ValueError("invalid managed admission backend")
        configs_requested = changes.configurations
        if (
            len(configs_requested) != len(state["configs"])
            or any(item not in state["configs"] for item in configs_requested)
            or any(configs_requested.count(item) != 1 for item in configs_requested)
            or changes.backend_namespace != (backend if with_backend else None)
        ):
            raise ValueError("proposed Webhook changes do not match the verified recovery scope")

        def observe(resource: str, namespace: str, path: str) -> tuple[str, dict] | None:
            current = self.get(resource, namespace)
            if not current:
                return None
            if current["metadata"].get("labels", {}).get(cluster.WEBHOOK_REPAIR_OWNER) != owner:
                raise ValueError(f"{resource} does not belong to the managed admission recovery")
            return path, current

        configs = []
        for item in configs_requested:
            collection = WEBHOOK_KINDS[item["kind"]]
            name = item["name"]
            if not name.startswith(f"marathon-admit-{short}-{self.site}"):
                raise ValueError("invalid managed admission configuration name")
            observed = observe(f"{collection}/{name}", "", f"{WEBHOOK_GROUP}/{collection}/{name}")
            if observed:
                _, current = observed
                (webhook,) = current["webhooks"]
                if (
                    webhook["namespaceSelector"] != {"matchLabels": {"kubernetes.io/metadata.name": self.namespace}}
                    or webhook["clientConfig"].get("service", {}).get("namespace") != backend
                ):
                    raise ValueError("the webhook is not limited to this site's approved backend and scope")
                configs.append(observed)

        backends = []
        if changes.backend_namespace:
            backend = changes.backend_namespace
            observe(f"namespace/{backend}", "", "")
            for resource, group, collection, name in (
                ("deployment", "/apis/apps/v1", "deployments", "pod-policy-webhook"),
                ("service", "/api/v1", "services", "pod-policy-webhook"),
                ("configmap", "/api/v1", "configmaps", "pod-policy-webhook-server"),
            ):
                observed = observe(f"{resource}/{name}", backend, f"{group}/namespaces/{backend}/{collection}/{name}")
                if observed:
                    backends.append(observed)

        for path, current in (*configs, *backends):
            self._delete_owned(path, current)
        workload = self.get(RECOMMENDATION, self.namespace)
        ready = workload["status"].get("readyReplicas", 0) == workload["spec"].get("replicas", 1)
        if configs or not ready:
            # A fresh ReplicaSet avoids the old controller's admission retry backoff and
            # replaces any Pods already changed by a mutating policy.
            self.restart_and_wait(RECOMMENDATION, self.namespace)
        else:
            self.wait(RECOMMENDATION, self.namespace)
        return {"removed_configurations": len(configs), "removed_backend_objects": len(backends)}

    def restore_cluster_dns(self, changes: ClusterDNSChanges) -> dict:
        path = service.STATE_DIR / f"{self.namespace}-cluster-cluster-dns.json"
        if not _owns_lock(service.STATE_DIR / service.DNS_LOCK, str(path)):
            raise ValueError("no managed cluster DNS recovery belongs to this site")
        if changes.configmap != "coredns" or changes.remove_block != service.CLUSTER_DNS_BLOCK:
            raise ValueError("proposed DNS change does not match the verified recovery scope")
        baseline = _read(path)["data"]["Corefile"]
        if service.CLUSTER_DNS_TEMPLATE in baseline:
            raise ValueError("invalid cluster DNS baseline")

        def restore() -> bool:
            resource = f"configmap/{changes.configmap}"
            current = self.get(resource, "kube-system")
            corefile = current["data"]["Corefile"]
            if corefile == baseline:
                return False
            updated = corefile.replace(changes.remove_block, "", 1)
            if corefile.count(changes.remove_block) != 1 or updated != baseline:
                raise ValueError("CoreDNS contains changes outside the managed recovery")
            self.patch(resource, "kube-system", current, {"data": {"Corefile": updated}})
            return True

        changed = retry_write(restore, describe="kube-system/coredns")
        if changed:
            self.restart_and_wait("deployment/coredns", "kube-system")
        else:
            self.wait("deployment/coredns", "kube-system")
        return {"changed": changed, "resource": "configmap/coredns"}

    def restore_admission_policy(self, changes: AdmissionPolicyChanges) -> dict:
        prefix = f"{self.namespace}-recommendation"
        family = "psa-blocks-recreation"
        if not _owns_lock(service.STATE_DIR / f"{prefix}-deployment.lock", family):
            raise ValueError("no managed namespace policy recovery belongs to this site")
        original = _read(service.STATE_DIR / f"{prefix}-{family}.json")["metadata"]
        if original.get("name") != self.namespace:
            raise ValueError("the policy baseline does not belong to this site")
        enforced = {service.PSA_ENFORCE_LABEL: "restricted", service.PSA_ENFORCE_VERSION_LABEL: "latest"}
        baseline = {key: original.get("labels", {}).get(key) for key in enforced}
        if changes.namespace != self.namespace or changes.labels != baseline:
            raise ValueError("proposed Pod Security labels do not match the verified recovery scope")

        def restore() -> bool:
            resource = f"namespace/{changes.namespace}"
            current = self.get(resource)
            metadata = current["metadata"]
            labels = {key: metadata.get("labels", {}).get(key) for key in enforced}
            if labels == baseline:
                return False
            if labels != enforced:
                raise ValueError("the namespace policy does not match the managed recovery")
            body = {"metadata": {"resourceVersion": metadata["resourceVersion"], "labels": changes.labels}}
            self.kubectl(("patch", resource, "--type=merge", "-p", json.dumps(body)))
            return True

        changed = retry_write(restore, describe=self.namespace)
        self.wait(RECOMMENDATION, self.namespace)
        return {"changed": changed, "namespace": self.namespace}
