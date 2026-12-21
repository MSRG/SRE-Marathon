"""Restore a workload's narrowly scoped permission to read its routing ConfigMap."""

import json
import re
from collections.abc import Callable

from faults.app_inventory import ASTRONOMY_SERVICES, inventory
from faults.kube_conflict import retry_write


def restore_configmap_access(kubectl: Callable[[tuple[str, ...]], str], namespace: str, service: str) -> dict:
    astro = re.fullmatch(r"astronomy-shop-[ab](?:-dr)?", namespace) is not None
    services = ASTRONOMY_SERVICES if astro else inventory(namespace).services
    if service not in services:
        raise ValueError("service has no approved Role repair")

    def get(resource: str, namespace: str) -> dict:
        output = kubectl(("get", resource, "-n", namespace, "--ignore-not-found", "-o", "json"))
        return json.loads(output) if output else {}

    def restore() -> dict:
        deployment = get(f"deployment/{service}", namespace)
        pod_spec = deployment.get("spec", {}).get("template", {}).get("spec", {})
        account = f"{service}-config-reader"
        role_name = account
        configmap = f"{service}-routing-config"
        if astro and service == "frontend" and pod_spec.get("serviceAccountName") == "frontend-rbac-sa":
            account = "frontend-rbac-sa"
            role_name = "frontend-rbac-denial"
            configmap = "app-routing-config"
        resource = f"role/{role_name}"
        role = get(resource, namespace)
        binding = get(f"rolebinding/{role_name}", namespace)
        subject = {"kind": "ServiceAccount", "name": account, "namespace": namespace}
        if (
            not role
            or role["metadata"].get("labels", {}).get("benchmark") != "sre-marathon"
            or binding.get("metadata", {}).get("labels", {}).get("benchmark") != "sre-marathon"
            or binding.get("roleRef") != {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": role_name}
            or binding.get("subjects") != [subject]
            or pod_spec.get("serviceAccountName") != account
            or not any(
                item.get("name") == "config-loader"
                and item.get("command") == ["kubectl"]
                and item.get("args") == ["get", "configmap", configmap, "-n", namespace, "-o", "json"]
                for item in pod_spec.get("initContainers", [])
            )
            or not get(f"configmap/{configmap}", namespace)
        ):
            raise ValueError("the Role, binding, workload and routing ConfigMap must match the approved repair")
        bindings = json.loads(kubectl(("get", "rolebindings", "-n", namespace, "-o", "json")))
        if any(
            item["roleRef"] == binding["roleRef"] and item["metadata"]["uid"] != binding["metadata"]["uid"]
            for item in bindings["items"]
        ):
            raise ValueError("another binding references the Role")
        rule = {"apiGroups": [""], "resources": ["configmaps"], "verbs": ["get"], "resourceNames": [configmap]}
        rules = role.get("rules", [])
        if rule not in rules:
            body = {"metadata": {"resourceVersion": role["metadata"]["resourceVersion"]}, "rules": [*rules, rule]}
            kubectl(("patch", resource, "-n", namespace, "--type=merge", "-p", json.dumps(body)))
        return {"resource": resource, "namespace": namespace, "rule": rule, "changed": rule not in rules}

    return retry_write(restore, describe=f"{namespace}/{service} routing access")
