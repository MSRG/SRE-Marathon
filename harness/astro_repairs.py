"""Constrained Kubernetes repairs for Astronomy Shop episodes."""

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from tempfile import NamedTemporaryFile

from faults.app_inventory import ASTRONOMY_SERVICES
from faults.cluster_actuators import GOGC_LIMIT_LABELS, GOGC_LIMIT_SPEC, LIMIT_RANGE_NAME
from faults.complex_actuators import (
    EDGE_WAF_JOB,
    FD_EXHAUSTION_JOB,
    LOAD_GENERATOR,
    ROUTING_NAMESPACE,
    SITE_LISTENERS,
    TRAFFIC_OVERLOAD_FLAG,
    VALKEY_FLOOD_JOB,
)
from faults.kube_conflict import retry_write
from faults.service_actuators import RWO_PVC_FAULT_LABEL, RWO_PVC_NAME, RWO_PVC_OWNER_LABEL, RWO_PVC_SPEC
from harness.flags import FLAGD_CONFIGMAP, FLAGD_DEPLOYMENT, FLAGD_DOCUMENT, OFF
from harness.rbac_repairs import restore_configmap_access
from harness.repair_requests import LoadGeneratorChanges

LOAD_GENERATOR_RESOURCE = f"deployment/{LOAD_GENERATOR}"
LOAD_GENERATOR_BASELINE_HOST = "http://mirage-site-router:8080"
LOAD_GENERATOR_ROUTING_ENV = frozenset({"LOCUST_HOST", "FLAGD_HOST", "FLAGD_OFREP_PORT"})

ZONE_LABEL = "topology.kubernetes.io/zone"
STOPPABLE_JOBS = {EDGE_WAF_JOB: "edge-waf-traffic", FD_EXHAUSTION_JOB: "fd-flood", VALKEY_FLOOD_JOB: "valkey"}


def job_terminated(job: dict) -> bool:
    status = job.get("status", {})
    return not status.get("active", 0) and any(
        condition.get("type") in {"Complete", "Failed"} and condition.get("status") == "True"
        for condition in status.get("conditions", [])
    )


def job_suspended(job: dict) -> bool:
    return job["spec"].get("suspend") is True and any(
        condition.get("type") == "Suspended" and condition.get("status") == "True"
        for condition in job.get("status", {}).get("conditions", [])
    )


@dataclass(frozen=True)
class AstroRepairs:
    namespace: str
    site: str
    kubectl: Callable[[tuple[str, ...]], str]

    def get(self, resource: str, namespace: str = "") -> dict:
        scope = ("-n", namespace) if namespace else ()
        output = self.kubectl(("get", resource, *scope, "--ignore-not-found", "-o", "json"))
        return json.loads(output) if output else {}

    def recreate_service(self, service: str) -> dict:
        if service not in ASTRONOMY_SERVICES:
            raise ValueError("service has no approved reconstruction path")
        resource = f"service/{service}"
        if self.get(resource, self.namespace):
            raise ValueError("the Service already exists")
        peer = f"astronomy-shop-{'b' if self.site == 'a' else 'a'}"
        if self.namespace.endswith("-dr"):
            peer += "-dr"
        reference = self.get(resource, peer)
        deployment = self.get(f"deployment/{service}", self.namespace)
        labels = deployment["spec"]["template"]["metadata"]["labels"]
        spec = reference.get("spec", {})
        selector = spec.get("selector") or {}
        if (
            spec.get("type") != "ClusterIP"
            or spec.get("clusterIP") in (None, "None")
            or spec.get("externalIPs")
            or not selector
            or any(labels.get(key) != value for key, value in selector.items())
        ):
            raise ValueError("the peer's Service must be an internal ClusterIP selecting this workload")
        manifest = {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {"name": service, "namespace": self.namespace},
            "spec": {key: value for key, value in spec.items() if key not in ("clusterIP", "clusterIPs")},
        }
        with NamedTemporaryFile(mode="w", suffix=".json", encoding="utf-8") as file:
            json.dump(manifest, file)
            file.flush()
            self.kubectl(("create", "-n", self.namespace, "-f", file.name))
        return {"resource": resource, "namespace": self.namespace, "reference_namespace": peer}

    def patch(self, resource: str, namespace: str, current: dict, change: dict) -> None:
        body = {**change, "metadata": {"resourceVersion": current["metadata"]["resourceVersion"]}}
        scope = ("-n", namespace) if namespace else ()
        self.kubectl(("patch", resource, *scope, "--type=merge", "-p", json.dumps(body)))

    def restart_and_wait(self, name: str, namespace: str) -> None:
        retry_write(
            lambda: self.kubectl(("rollout", "restart", name, "-n", namespace)),
            describe=f"{namespace}/{name}",
        )
        self.wait(name, namespace)

    def wait(self, name: str, namespace: str) -> None:
        self.kubectl(("rollout", "status", name, "-n", namespace, "--timeout=95s"))

    def delete_network_policy(self, service: str) -> dict:
        if service not in ASTRONOMY_SERVICES:
            raise ValueError("service has no approved NetworkPolicy repair")
        resource = f"networkpolicy/marathon-deny-all-{service}"
        policy = self.get(resource, self.namespace)
        if policy:
            deployment = self.get(f"deployment/{service}", self.namespace)
            labels = deployment["spec"]["template"]["metadata"]["labels"]
            spec = policy["spec"]
            if (
                not labels
                or spec.get("podSelector") != {"matchLabels": labels}
                or set(spec.get("policyTypes", [])) != {"Ingress", "Egress"}
                or spec.get("ingress")
                or spec.get("egress")
            ):
                raise ValueError("the policy does not match the approved workload isolation policy")
            self.kubectl(("delete", resource, "-n", self.namespace, "--ignore-not-found", "--wait=false"))
        return {"resource": resource, "namespace": self.namespace, "changed": bool(policy)}

    def dns_evidence(self, service: str) -> tuple[dict, str, list[str]]:
        if service not in ASTRONOMY_SERVICES:
            raise ValueError("service has no approved CoreDNS repair")
        config = self.get("configmap/coredns", "kube-system")
        domain = f"{service}.{self.namespace}.svc.cluster.local"
        corefile = config["data"]["Corefile"]
        rule = rf"(?m)^[ \t]+template IN ANY {re.escape(domain)} \{{\n[ \t]+rcode NXDOMAIN\n[ \t]+\}}\n"
        return config, rule, re.findall(rule, corefile)

    def update_dns_rule(self, service: str) -> dict:
        config, rule, matches = self.dns_evidence(service)
        if matches:
            corefile = re.sub(rule, "", config["data"]["Corefile"])
            self.patch("configmap/coredns", "kube-system", config, {"data": {"Corefile": corefile}})
            self.restart_and_wait("deployment/coredns", "kube-system")
        return {"resource": "configmap/coredns", "namespace": "kube-system", "removed": len(matches)}

    def restore_rbac_rule(self, service: str) -> dict:
        return restore_configmap_access(self.kubectl, self.namespace, service)

    def _load_generator(self) -> tuple[dict, bool]:
        if self.namespace not in SITE_LISTENERS:
            raise ValueError("the shared load generator can only be repaired from an Astronomy Shop owner site")
        current = self.get(LOAD_GENERATOR_RESOURCE, ROUTING_NAMESPACE)
        labels = current.get("metadata", {}).get("labels", {})
        if labels.get("app.kubernetes.io/name") != LOAD_GENERATOR or labels.get("mirage.io/plane") != "workload":
            raise ValueError("the shared load generator does not match the managed workload")
        containers = current["spec"]["template"]["spec"]["containers"]
        container = next(item for item in containers if item["name"] == LOAD_GENERATOR)
        entries = [item for item in container.get("env", []) if item["name"] in LOAD_GENERATOR_ROUTING_ENV]
        routing = {item["name"]: item.get("value") for item in entries}
        if len(routing) != len(entries) or any(set(item) != {"name", "value"} for item in entries):
            raise ValueError("the shared load generator uses unsupported routing variables")
        if routing == {"LOCUST_HOST": LOAD_GENERATOR_BASELINE_HOST}:
            return current, False
        expected = {
            "LOCUST_HOST": f"http://mirage-site-router:{SITE_LISTENERS[self.namespace]}",
            "FLAGD_HOST": f"flagd.{self.namespace}.svc.cluster.local",
            "FLAGD_OFREP_PORT": "8016",
        }
        if routing != expected:
            raise ValueError("the shared load generator routing does not match this site's managed configuration")
        return current, True

    def _traffic_flag(self) -> tuple[dict, dict, dict]:
        configmap = self.get(f"configmap/{FLAGD_CONFIGMAP}", self.namespace)
        document = json.loads(configmap["data"][FLAGD_DOCUMENT])
        flag = document["flags"][TRAFFIC_OVERLOAD_FLAG]
        if flag.get("defaultVariant") not in {OFF, "on"} or OFF not in flag.get("variants", {}):
            raise ValueError("the site traffic flag has no supported off baseline")
        return configmap, document, flag

    def load_generator_evidence(self) -> dict:
        current, override = self._load_generator()
        _, _, flag = self._traffic_flag()

        def routing(spec: dict) -> dict:
            container = next((item for item in spec["containers"] if item["name"] == LOAD_GENERATOR), {})
            return {
                item["name"]: item.get("value")
                for item in container.get("env", [])
                if item["name"] in LOAD_GENERATOR_ROUTING_ENV
            }

        selector = ",".join(f"{key}={value}" for key, value in current["spec"]["selector"]["matchLabels"].items())
        replicasets = json.loads(self.kubectl(
            ("get", "replicasets", "-n", ROUTING_NAMESPACE, "-l", selector, "-o", "json")
        ))["items"]
        uid = current["metadata"]["uid"]
        references = [
            {
                "name": item["metadata"]["name"],
                "revision": item["metadata"].get("annotations", {}).get("deployment.kubernetes.io/revision"),
                "routing": routing(item["spec"]["template"]["spec"]),
            }
            for item in replicasets
            if any(ref.get("controller") and ref.get("uid") == uid for ref in item["metadata"].get("ownerReferences", []))
        ]
        return {
            "resource": LOAD_GENERATOR_RESOURCE,
            "namespace": ROUTING_NAMESPACE,
            "site_override": override,
            "flag": TRAFFIC_OVERLOAD_FLAG,
            "variant": flag["defaultVariant"],
            "routing": routing(current["spec"]["template"]["spec"]),
            "replicaset_history": references,
        }

    def restore_load_generator(self, changes: LoadGeneratorChanges) -> dict:
        """Apply a caller-specified change to the managed shared routing variables."""
        if (
            changes.deployment != LOAD_GENERATOR
            or changes.flag != TRAFFIC_OVERLOAD_FLAG
            or changes.variant != OFF
            or changes.locust_host != LOAD_GENERATOR_BASELINE_HOST
            or set(changes.remove_environment) != LOAD_GENERATOR_ROUTING_ENV - {"LOCUST_HOST"}
            or len(changes.remove_environment) != 2
        ):
            raise ValueError("proposed load-generator changes do not match the verified recovery scope")
        _, site_override = self._load_generator()

        def disable_flag() -> bool:
            resource = f"configmap/{FLAGD_CONFIGMAP}"
            configmap, document, flag = self._traffic_flag()
            if flag["defaultVariant"] == OFF:
                return False
            flag["defaultVariant"] = changes.variant
            self.patch(resource, self.namespace, configmap, {"data": {FLAGD_DOCUMENT: json.dumps(document)}})
            return True

        flag_changed = retry_write(disable_flag, describe=f"{self.namespace}/{FLAGD_CONFIGMAP}")
        if flag_changed or site_override:
            self.restart_and_wait(f"deployment/{FLAGD_DEPLOYMENT}", self.namespace)

        def restore_routing() -> bool:
            current, changed = self._load_generator()
            if changed:
                containers = current["spec"]["template"]["spec"]["containers"]
                container = next(item for item in containers if item["name"] == LOAD_GENERATOR)
                env = [
                    item for item in container["env"]
                    if item["name"] != "LOCUST_HOST" and item["name"] not in changes.remove_environment
                ]
                # The workload manifest places LOCUST_HOST before LOCUST_HEADLESS.
                index = next(index for index, item in enumerate(env) if item["name"] == "LOCUST_HEADLESS")
                env.insert(index, {"name": "LOCUST_HOST", "value": changes.locust_host})
                container["env"] = env
                self.patch(
                    LOAD_GENERATOR_RESOURCE,
                    ROUTING_NAMESPACE,
                    current,
                    {"spec": {"template": {"spec": {"containers": containers}}}},
                )
            return changed

        routing_changed = retry_write(restore_routing, describe=f"{ROUTING_NAMESPACE}/{LOAD_GENERATOR_RESOURCE}")
        self.wait(LOAD_GENERATOR_RESOURCE, ROUTING_NAMESPACE)
        _, site_override = self._load_generator()
        _, _, flag = self._traffic_flag()
        if site_override or flag["defaultVariant"] != changes.variant:
            raise ValueError("the load generator or the site traffic flag differs from the requested configuration")
        return {
            "flag_changed": flag_changed, "routing_changed": routing_changed,
            "resource": LOAD_GENERATOR_RESOURCE, "namespace": ROUTING_NAMESPACE,
            "site_override": site_override, "flag": changes.flag, "variant": flag["defaultVariant"],
        }

    def managed_limit_range(self) -> dict:
        return self.get(f"limitrange/{LIMIT_RANGE_NAME}", self.namespace)

    def _delete_observed(self, collection: str, current: dict) -> None:
        metadata = current["metadata"]
        body = {
            "apiVersion": "v1",
            "kind": "DeleteOptions",
            "preconditions": {field: metadata[field] for field in ("uid", "resourceVersion")},
        }
        path = f"/api/v1/namespaces/{self.namespace}/{collection}/{metadata['name']}"
        with NamedTemporaryFile(mode="w", suffix=".json", encoding="utf-8") as file:
            json.dump(body, file)
            file.flush()
            self.kubectl(("delete", "--raw", path, "-f", file.name))

    def remove_managed_limit_range(self, name: str) -> dict:
        if name != LIMIT_RANGE_NAME:
            raise ValueError("LimitRange has no approved removal")
        current = self.managed_limit_range()
        if current:
            metadata = current["metadata"]
            if (
                metadata.get("namespace") != self.namespace
                or metadata.get("labels") != GOGC_LIMIT_LABELS
                or current["spec"] != GOGC_LIMIT_SPEC
            ):
                raise ValueError("LimitRange does not match the managed runtime fault")
            self._delete_observed("limitranges", current)
        return {"resource": f"limitrange/{name}", "namespace": self.namespace, "changed": bool(current)}

    def managed_frontend_claim(self) -> dict:
        return self.get(f"persistentvolumeclaim/{RWO_PVC_NAME}", self.namespace)

    def remove_managed_frontend_claim(self, name: str) -> dict:
        if name != RWO_PVC_NAME:
            raise ValueError("PVC has no approved removal")
        resource = f"persistentvolumeclaim/{name}"
        result = {"resource": resource, "namespace": self.namespace, "changed": False}
        claim = self.managed_frontend_claim()
        if not claim:
            return result

        metadata, spec = claim["metadata"], claim["spec"]
        deployment = self.get("deployment/frontend", self.namespace)
        owner_uid = deployment["metadata"]["uid"] if deployment else None
        spec_without_binding = {key: value for key, value in spec.items() if key != "volumeName"}
        if (
            not owner_uid
            or metadata.get("namespace") != self.namespace
            or metadata.get("labels") != {**RWO_PVC_FAULT_LABEL, RWO_PVC_OWNER_LABEL: owner_uid}
            or spec_without_binding != RWO_PVC_SPEC
            or spec.get("volumeName", f"pvc-{metadata['uid']}") != f"pvc-{metadata['uid']}"
        ):
            raise ValueError("PVC does not match the managed frontend fault")

        def references_claim(pod_spec: dict) -> bool:
            return any(
                (volume.get("persistentVolumeClaim") or {}).get("claimName") == name
                for volume in pod_spec.get("volumes", [])
            )

        if references_claim(deployment["spec"]["template"]["spec"]):
            raise ValueError("the frontend Deployment still references the PVC")
        pods = self.get("pods", self.namespace)["items"]
        if any(references_claim(pod["spec"]) for pod in pods):
            raise ValueError("a Pod still references the PVC")
        if not metadata.get("deletionTimestamp"):
            self._delete_observed("persistentvolumeclaims", claim)
            result["changed"] = True
        self.kubectl(("wait", "--for=delete", resource, "-n", self.namespace, "--timeout=45s"))
        return result

    def stop_managed_job(self, name: str) -> dict:
        if name not in STOPPABLE_JOBS:
            raise ValueError("Job has no approved stop operation")
        resource = f"job/{name}"

        def suspend() -> tuple[str | None, bool]:
            job = self.get(resource, self.namespace)
            if not job:
                return None, False
            spec = job["spec"]
            pod = spec["template"]["spec"]
            if (
                job["metadata"].get("labels", {}).get("benchmark") != "sre-marathon"
                or pod.get("restartPolicy") != "Never"
                or [item.get("name") for item in pod.get("containers", [])] != [STOPPABLE_JOBS[name]]
            ):
                raise ValueError("Job does not match the approved managed workload")
            if job_terminated(job):
                return None, False
            if not spec.get("suspend"):
                self.patch(resource, self.namespace, job, {"spec": {"suspend": True}})
                return job["metadata"]["uid"], True
            return job["metadata"]["uid"], False

        uid, changed = retry_write(suspend, describe=f"{self.namespace}/{name}")
        suspended = uid is not None
        if uid:
            deadline = time.monotonic() + 45
            while True:
                current = self.get(resource, self.namespace)
                if not current or current["metadata"]["uid"] != uid:
                    raise ValueError("managed Job identity changed while stopping it")
                if job_terminated(current):
                    suspended = False
                    break
                if job_suspended(current):
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError("managed Job did not suspend or reach a terminal condition")
                time.sleep(1)
        return {"resource": resource, "namespace": self.namespace, "suspended": suspended, "changed": changed}

    def gateway_reference(self) -> str:
        peer = self.namespace.removesuffix("-dr") if self.namespace.endswith("-dr") else f"{self.namespace}-dr"
        return self.get("configmap/valkey-gateway", peer)["data"]["haproxy.cfg"]

    def create_configmap(self, value: str) -> dict:
        if value != self.gateway_reference():
            raise ValueError("haproxy.cfg must match the same site's reference gateway configuration")
        resource = "configmap/valkey-gateway"
        current = self.get(resource, self.namespace)
        if current and current.get("data") != {"haproxy.cfg": value}:
            raise ValueError("the ConfigMap exists with different data; use a ConfigMap key edit")
        if not current:
            output = self.kubectl(
                (
                    "create",
                    "configmap",
                    "valkey-gateway",
                    "-n",
                    self.namespace,
                    f"--from-literal=haproxy.cfg={value}",
                    "-o",
                    "json",
                )
            )
            uid = json.loads(output)["metadata"]["uid"]
        else:
            uid = current["metadata"]["uid"]
        self.wait("deployment/valkey-gateway", self.namespace)
        # Cart can retain a stale Valkey connection after the Gateway outage. Roll it once per
        # recreated ConfigMap, even if the first call timed out after the create.
        cart = self.get("deployment/cart", self.namespace)
        annotation = "mirage.io/gateway-configmap-uid"
        template = cart["spec"]["template"]
        if template["metadata"].get("annotations", {}).get(annotation) != uid:
            self.patch(
                "deployment/cart",
                self.namespace,
                cart,
                {"spec": {"template": {"metadata": {"annotations": {annotation: uid}}}}},
            )
        self.wait("deployment/cart", self.namespace)
        return {"resource": resource, "namespace": self.namespace, "changed": not current}

    @property
    def state_namespace(self) -> str:
        return f"astronomy-state-{self.site}"

    def valkey_storage(self) -> tuple[dict, str]:
        state = self.state_namespace
        workload = self.get("statefulset/valkey-dr", state)
        claim = self.get("pvc/data-valkey-dr-0", state)
        volume_name = claim["spec"]["volumeName"]
        volume = self.get(f"pv/{volume_name}")
        ref = volume["spec"]["claimRef"]
        if (ref["namespace"], ref["name"], ref["uid"]) != (state, "data-valkey-dr-0", claim["metadata"]["uid"]):
            raise ValueError("the volume is not bound to this site's Valkey claim")
        terms = volume["spec"]["nodeAffinity"]["required"]["nodeSelectorTerms"]
        if len(terms) != 1 or terms[0].get("matchFields") or len(terms[0].get("matchExpressions", [])) != 1:
            raise ValueError("the volume does not have a single node constraint")
        expression = terms[0]["matchExpressions"][0]
        if (
            expression["key"] != "kubernetes.io/hostname"
            or expression["operator"] != "In"
            or len(expression["values"]) != 1
        ):
            raise ValueError("the volume is not pinned to a single node hostname")
        node = self.get(f"node/{expression['values'][0]}")
        return workload, node["metadata"]["labels"][ZONE_LABEL]

    def set_statefulset_zone(self, zone: str) -> dict:
        workload, volume_zone = self.valkey_storage()
        if zone != volume_zone or zone not in ("z-a", "z-b"):
            raise ValueError("zone must match the node bound to the Valkey PV")
        resource = "statefulset/valkey-dr"
        state = self.state_namespace
        pod_spec = workload["spec"]["template"]["spec"]
        if pod_spec["nodeSelector"].get(ZONE_LABEL) != zone:
            self.patch(
                resource, state, workload, {"spec": {"template": {"spec": {"nodeSelector": {ZONE_LABEL: zone}}}}}
            )
        pod = self.get("pod/valkey-dr-0", state)
        if pod and pod["spec"].get("nodeSelector", {}).get(ZONE_LABEL) != zone:
            if not any(
                owner.get("uid") == workload["metadata"]["uid"] for owner in pod["metadata"].get("ownerReferences", [])
            ):
                raise ValueError("the pod is not owned by the approved StatefulSet")
            self.kubectl(("delete", "pod/valkey-dr-0", "-n", state, "--ignore-not-found", "--wait=false"))
        self.wait(resource, state)
        return {"resource": resource, "namespace": state, "zone": zone}
