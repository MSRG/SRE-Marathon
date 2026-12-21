"""Deploy Online Boutique from pinned images into the selected application sites.

Omitting --site retains the primary namespace; --site both deploys independent
instances using the profile bindings. Each Helm release uses its own namespace
and zone selector. The chart tree must match the image pin before deployment.
"""

import argparse
import json
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml
from sregym.service.apps.base import Application
from sregym.service.kubectl import KubeCtl

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from faults.app_inventory import deployment_sites  # noqa: E402

PROFILE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(PROFILE_DIR.parents[2]))
from harness import source_tree  # noqa: E402 — a checkout or an export, see its docstring

METADATA = PROFILE_DIR / "mirage-online-boutique.json"
IMAGE_PIN = PROFILE_DIR / "image-pin.json"
VALUES = PROFILE_DIR / "values-kind.yaml"
DEFAULT_FORK = source_tree.SERVICES_SOURCE
APP_SUBDIR = "online-boutique"
ZONE_KEY = "topology.kubernetes.io/zone"
COLLECTOR_TARGET = "otel-agent-collector.observe-agent.svc.cluster.local"
# The chart's cart store, deployed with the release but not built by build_images.py.
CART_STORE = "redis-cart"


def load_profile() -> dict[str, Any]:
    return json.loads(METADATA.read_text())["Deployment Profile"]


def load_image_pin() -> dict[str, Any]:
    """The monorepo-built images are the only admissible source; no pin is a hard failure."""
    if not IMAGE_PIN.is_file():
        raise RuntimeError(
            f"{IMAGE_PIN} not found — run `uv run python envs/apps/online-boutique/build_images.py` first"
        )
    pin = json.loads(IMAGE_PIN.read_text())
    if pin.get("source_dirty"):
        print(f"warning: images were built from a dirty monorepo tree (tag {pin['image_tag']})")
    return pin


def namespace_manifests(namespace: str, site: str) -> list[dict[str, Any]]:
    """The namespace and its alias to the shared collector, labelled like the core app's stacks."""
    labels = {"app.kubernetes.io/part-of": APP_SUBDIR, "mirage.io/site": site}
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


def dynamic_values(zone: str) -> dict[str, Any]:
    return {"nodeSelector": {ZONE_KEY: zone}}


def check_chart_pin(fork: Path, pin: dict[str, Any]) -> Path:
    """The chart deploys only at the tree the images were pinned with."""
    chart_dir = f"{APP_SUBDIR}/helm-chart"
    tree = source_tree.resolve(fork, scope=chart_dir)
    if source_tree.tree_hash(tree, chart_dir) != pin["chart_tree"] or tree.dirty is not False:
        raise RuntimeError(
            f"{fork / APP_SUBDIR}/helm-chart is not the pinned chart tree {pin['chart_tree']} — "
            "check out the pinned commit or rebuild the images"
        )
    return fork / APP_SUBDIR / "helm-chart"


def helm_major_version() -> int:
    version = subprocess.check_output(["helm", "version", "--template", "{{.Version}}"], text=True).strip()
    return int(version.removeprefix("v").split(".", 1)[0])


def apply_resources(resources: list[dict[str, Any]]) -> None:
    subprocess.run(
        ["kubectl", "apply", "--server-side", "--force-conflicts", "--filename", "-"],
        input=yaml.safe_dump_all(resources, sort_keys=False),
        text=True,
        check=True,
    )


def _helm_values(pin: dict[str, Any], dynamic: str) -> list[str]:
    return [
        "--values",
        str(VALUES),
        "--values",
        dynamic,
        # --set-string: an all-numeric short SHA would otherwise be parsed as a number.
        "--set-string",
        f"images.repository={pin['image_repository']}",
        "--set-string",
        f"images.tag={pin['image_tag']}",
    ]


def helm_install(chart: Path, release: str, namespace: str, pin: dict[str, Any], zone: str) -> None:
    with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml") as dynamic:
        yaml.safe_dump(dynamic_values(zone), dynamic, sort_keys=False)
        dynamic.flush()
        command = ["helm", "upgrade", "--install", release, str(chart), "--namespace", namespace]
        command += _helm_values(pin, dynamic.name)
        if helm_major_version() >= 4:
            command.append("--force-conflicts")
        subprocess.run(command, check=True)


def helm_template(chart: Path, release: str, namespace: str, pin: dict[str, Any], zone: str) -> list[dict[str, Any]]:
    """The resources `helm_install` would apply, rendered without a cluster.

    The update-patch injector (`faults.app_patch_actuator`) renders a patched chart this way, so a
    patch's manifest hunks reach the cluster exactly as a redeploy would carry them.
    """
    with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml") as dynamic:
        yaml.safe_dump(dynamic_values(zone), dynamic, sort_keys=False)
        dynamic.flush()
        command = ["helm", "template", release, str(chart), "--namespace", namespace]
        rendered = subprocess.run(command + _helm_values(pin, dynamic.name), check=True, capture_output=True, text=True)
    return [doc for doc in yaml.safe_load_all(rendered.stdout) if doc]


def wait_for_rollout(kubectl: KubeCtl, namespace: str, workloads: list[str]) -> None:
    for workload in workloads:
        kubectl.exec_command_checked(
            f"kubectl rollout status deployment/{shlex.quote(workload)} --namespace {shlex.quote(namespace)} --timeout=600s"
        )


class OnlineBoutique(Application):
    """Deploy the selected Online Boutique sites from the pinned images."""

    def __init__(self) -> None:
        super().__init__(str(METADATA))
        self.load_app_json()
        self.kubectl = KubeCtl()

    def deploy(self, site: str | None = None) -> None:
        profile = load_profile()
        pin = load_image_pin()
        fork = source_tree.services_source()
        chart = check_chart_pin(fork, pin)
        for binding in deployment_sites(APP_SUBDIR, site):
            apply_resources(namespace_manifests(binding.namespace, binding.zone))
            helm_install(chart, self.helm_configs["release_name"], binding.namespace, pin, binding.zone)
            wait_for_rollout(self.kubectl, binding.namespace, [*profile["services"], CART_STORE])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--site", choices=("z-a", "z-b", "both"), help="omit to deploy only the configured primary site"
    )
    args = parser.parse_args()
    OnlineBoutique().deploy(args.site)


if __name__ == "__main__":
    main()
