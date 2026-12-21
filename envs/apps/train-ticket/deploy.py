"""Deploy Train Ticket at the pinned manifest tree into the selected application sites.

Omitting --site retains the primary namespace. --site both renders independent
application and infrastructure instances using each site's namespace and zone.
Configuration and Services precede infrastructure, then the Java canary and waves
of application services. --only selects Deployments; --render prints manifests
without applying them.
"""

import argparse
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import manifests
import yaml
from pin_images import load_pin
from sregym.service.apps.base import Application
from sregym.service.kubectl import KubeCtl

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from faults.app_inventory import deployment_sites  # noqa: E402
from harness import source_tree  # noqa: E402 — a checkout or an export, see its docstring

COLLECTOR_TARGET = "otel-agent-collector.observe-agent.svc.cluster.local"
# One Java service goes up alone before the waves: the agent attaches, Nacos registers it, its series arrive.
CANARY = "ts-station-service"
WAVES = 3
APPLY_CHUNK = 10
ROLLOUT_TIMEOUT = "600s"


def check_manifests_pin(checkout: Path, pin: dict[str, Any]) -> None:
    """The manifests deploy only at the tree the images were pinned with."""
    yamls = str(manifests.UPSTREAM_YAMLS)
    tree = source_tree.resolve(checkout, scope=yamls)
    if source_tree.tree_hash(tree, yamls) != pin["manifests_tree"] or tree.dirty is not False:
        raise RuntimeError(
            f"{checkout / yamls} is not the pinned manifests tree {pin['manifests_tree']} — "
            "check out the pinned commit or re-pin the images"
        )


def namespace_manifests(namespace: str, site: str) -> list[dict[str, Any]]:
    """The namespace and its alias to the shared collector, labelled like the core app's stacks."""
    labels = {"app.kubernetes.io/part-of": manifests.APP, "mirage.io/site": site}
    return [
        {
            "apiVersion": "v1",
            "kind": "Namespace",
            "metadata": {"name": namespace, "labels": {"mirage.io/plane": "application", "mirage.io/site": site}},
        },
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {"name": "otel-collector", "namespace": namespace, "labels": labels},
            "spec": {"type": "ExternalName", "externalName": COLLECTOR_TARGET},
        },
    ]


def stages(resources: list[dict[str, Any]], infrastructure: list[str]) -> list[tuple[str, list[dict[str, Any]]]]:
    """The apply order: configuration, infrastructure, the canary, the waves, the workload.

    Everything that is not a Deployment goes first in one stage. The application Deployments
    keep the renderer's order (alphabetical, the dashboard last) and are cut into equal waves.
    """
    deployments = [r for r in resources if r["kind"] == "Deployment"]
    by_name = {r["metadata"]["name"]: r for r in deployments}
    application = [
        r for r in deployments if r["metadata"]["name"] not in {*infrastructure, CANARY, manifests.WORKLOAD_DRIVER}
    ]
    size = -(-len(application) // WAVES)
    waves = [application[start : start + size] for start in range(0, len(application), size)]
    return [
        ("configuration", [r for r in resources if r["kind"] != "Deployment"]),
        ("infrastructure", [by_name[name] for name in infrastructure]),
        ("canary", [by_name[CANARY]]),
        *((f"wave {index}", wave) for index, wave in enumerate(waves, start=1)),
        ("workload", [by_name[manifests.WORKLOAD_DRIVER]]),
    ]


def apply_resources(resources: list[dict[str, Any]], chunk: int = APPLY_CHUNK) -> None:
    """Server-side apply in small chunks: one 75-object request has stalled this host's API server."""
    for start in range(0, len(resources), chunk):
        subprocess.run(
            ["kubectl", "apply", "--server-side", "--force-conflicts", "--filename", "-"],
            input=yaml.safe_dump_all(resources[start : start + chunk], sort_keys=False),
            text=True,
            check=True,
        )


def wait_for_rollout(kubectl: KubeCtl, namespace: str, workloads: list[str]) -> None:
    for workload in workloads:
        kubectl.exec_command_checked(
            f"kubectl rollout status deployment/{shlex.quote(workload)} "
            f"--namespace {shlex.quote(namespace)} --timeout={ROLLOUT_TIMEOUT}"
        )


class TrainTicket(Application):
    """Deploy the selected Train Ticket sites from pinned manifests and images."""

    def __init__(self) -> None:
        super().__init__(str(manifests.METADATA))
        self.load_app_json()
        self.kubectl = KubeCtl()

    def render(self, checkout: Path) -> list[dict[str, Any]]:
        pin = load_pin()
        check_manifests_pin(checkout, pin)
        profile = manifests.load_profile()
        profile = {**profile, "zone": getattr(self, "zone", profile["zone"])}
        return manifests.render(
            manifests.load_upstream(checkout),
            profile,
            self.namespace,
            manifests.LOCUSTFILE.read_text(),
            registry=pin["image_registry"],
        )

    def deploy(self, checkout: Path, only: list[str]) -> None:
        profile = manifests.load_profile()
        resources = self.render(checkout)
        planned = stages(resources, profile["infrastructure"])
        if only:
            wanted = [r for r in resources if r["kind"] == "Deployment" and r["metadata"]["name"] in only]
            if len(wanted) != len(only):
                raise RuntimeError(f"not every name in {only} is a rendered Deployment")
            planned = [planned[0], ("only", wanted)]
        apply_resources(namespace_manifests(self.namespace, getattr(self, "zone", profile["zone"])))
        for name, batch in planned:
            print(f"==> {name}: {len(batch)} resources", flush=True)
            apply_resources(batch)
            deployments = [r["metadata"]["name"] for r in batch if r["kind"] == "Deployment"]
            if deployments:
                wait_for_rollout(self.kubectl, self.namespace, deployments)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=source_tree.services_source())
    parser.add_argument("--render", action="store_true", help="print the rendered resources; touch nothing")
    parser.add_argument(
        "--site", choices=("z-a", "z-b", "both"), help="omit to deploy only the configured primary site"
    )
    parser.add_argument(
        "--only", action="append", default=[], metavar="DEPLOYMENT", help="apply one Deployment (repeatable)"
    )
    args = parser.parse_args()
    rendered = []
    for binding in deployment_sites(manifests.APP, args.site):
        app = TrainTicket()
        app.namespace, app.zone = binding.namespace, binding.zone
        if args.render:
            rendered.extend(namespace_manifests(binding.namespace, binding.zone))
            rendered.extend(app.render(args.checkout))
        else:
            app.deploy(args.checkout, args.only)
    if args.render:
        sys.stdout.write(yaml.safe_dump_all(rendered, sort_keys=False))


if __name__ == "__main__":
    main()
