import argparse
import json
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml
from site_profile import (
    Site,
    app_namespace_manifests,
    app_values,
    dump_manifests,
    load_inventory,
    postgres_failback_manifests,
    router_manifests,
    state_manifests,
)
from sregym.service.apps.astronomy_shop import AstronomyShop
from sregym.service.apps.base import Application
from sregym.service.helm import Helm
from sregym.service.kubectl import KubeCtl

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from envs.helm_cache import resolve_chart  # noqa: E402

PROFILE_DIR = Path(__file__).resolve().parent
OVERLAY_DIR = PROFILE_DIR / "overlays"
METADATA = PROFILE_DIR / "mirage-astronomy-shop.json"
CHART_REPOSITORY = "https://open-telemetry.github.io/opentelemetry-helm-charts"
CNPG_REPOSITORY = "https://cloudnative-pg.github.io/charts"
STRIMZI_REPOSITORY = "https://strimzi.io/charts/"
CNPG_NAMESPACE = "cnpg-system"
STRIMZI_NAMESPACE = "strimzi-system"
IMAGE_PIN = PROFILE_DIR / "image-pin.json"
FLAGD_CORPUS = PROFILE_DIR / "flagd" / "demo.flagd.json"
# The chart's own name: every consumer patches this, so the content must live here.
FLAGD_CONFIGMAP = "flagd-config"
SERVICE_PROBE_COMPONENTS = {
    "ad",
    "cart",
    "checkout",
    "currency",
    "email",
    "frontend",
    "frontend-proxy",
    "image-provider",
    "llm",
    "load-generator",
    "payment",
    "product-catalog",
    "product-reviews",
    "quote",
    "recommendation",
    "shipping",
}
CHART_COMPONENTS = SERVICE_PROBE_COMPONENTS | {"accounting", "flagd", "fraud-detection"}
DR_CONSUMERS = ("accounting", "fraud-detection")
# A first rollout on a slow-disk host unpacks every image on every node; the default 600s deadline
# fails it while containerd is still creating containers.
ROLLOUT_DEADLINE_SECONDS = 1200


def helm_major_version() -> int:
    version = subprocess.check_output(["helm", "version", "--template", "{{.Version}}"], text=True).strip()
    return int(version.removeprefix("v").split(".", 1)[0])


def load_image_pin() -> dict[str, str]:
    """The fork-built images are the only admissible source; an absent pin is a hard failure
    rather than a silent fall back to the chart's published upstream images."""
    if not IMAGE_PIN.is_file():
        raise RuntimeError(
            f"{IMAGE_PIN} not found — run `uv run python envs/apps/astronomy-shop/build_images.py` first"
        )
    pin = json.loads(IMAGE_PIN.read_text())
    if pin.get("source_dirty"):
        print(f"warning: images were built from a dirty fork worktree (tag {pin['image_tag']})")
    return pin


def apply_flagd_corpus(namespace: str) -> None:
    """Mount the fork's flagd corpus in place of the chart's, which lacks the injection flags."""
    if not FLAGD_CORPUS.is_file():
        raise RuntimeError(f"{FLAGD_CORPUS} not found — run build_images.py to sync it from the fork")
    manifest = subprocess.check_output(
        [
            "kubectl",
            "create",
            "configmap",
            FLAGD_CONFIGMAP,
            f"--from-file={FLAGD_CORPUS.name}={FLAGD_CORPUS}",
            "--namespace",
            namespace,
            "--dry-run=client",
            "--output",
            "yaml",
        ],
        text=True,
    )
    subprocess.run(["kubectl", "apply", "--filename", "-"], input=manifest, text=True, check=True)


def patch_profile(kubectl: KubeCtl, namespace: str) -> None:
    output = kubectl.exec_command_checked(
        f"kubectl get deployments --namespace {shlex.quote(namespace)} "
        "--selector app.kubernetes.io/part-of=opentelemetry-demo --output name"
    )
    deployments = output.splitlines()
    if not deployments:
        raise RuntimeError("Astronomy Shop deployments were not created")

    for deployment in deployments:
        kubectl.exec_command_checked(
            f"kubectl patch {shlex.quote(deployment)} --namespace {shlex.quote(namespace)} --type merge "
            f"""--patch '{{"spec":{{"progressDeadlineSeconds":{ROLLOUT_DEADLINE_SECONDS}}}}}'"""
        )
        component = deployment.split("/", 1)[1]
        if component not in CHART_COMPONENTS:
            continue
        patches = []
        if component in SERVICE_PROBE_COMPONENTS:
            patches.append("service-probe-patch.yaml")
        elif component == "flagd":
            patches.append("flagd-probe-patch.yaml")

        for patch in patches:
            kubectl.exec_command_checked(
                f"kubectl patch {shlex.quote(deployment)} --namespace {shlex.quote(namespace)} "
                f"--type json --patch-file {shlex.quote(str(OVERLAY_DIR / patch))}"
            )


def wait_for_app_rollout(kubectl: KubeCtl, namespace: str) -> None:
    kubectl.exec_command_checked(
        f"kubectl rollout status deployment --namespace {shlex.quote(namespace)} "
        f"--selector app.kubernetes.io/part-of=opentelemetry-demo --timeout={ROLLOUT_DEADLINE_SECONDS}s"
    )


def install_operator(name: str, chart: str, version: str, namespace: str, extra_args: list[str]) -> None:
    command = [
        "helm",
        "upgrade",
        "--install",
        name,
        resolve_chart(chart, version),
        "--namespace",
        namespace,
        "--create-namespace",
        "--version",
        version,
        "--wait",
        "--timeout",
        "10m",
        *extra_args,
    ]
    command.append("--rollback-on-failure" if helm_major_version() >= 4 else "--atomic")
    subprocess.run(command, check=True)


def apply_resources(resources: list[dict[str, object]]) -> None:
    subprocess.run(
        ["kubectl", "apply", "--server-side", "--force-conflicts", "--filename", "-"],
        input=dump_manifests(resources),
        text=True,
        check=True,
    )


def deploy_stateful_tier(kubectl: KubeCtl, sites: tuple[Site, ...]) -> None:
    resources: list[dict[str, object]] = []
    for site in sites:
        resources.extend(state_manifests(site))
    apply_resources(resources)

    for site in sites:
        namespace = site.state_namespace
        rendered = subprocess.check_output(
            [
                "kubectl",
                "create",
                "configmap",
                "postgresql-init",
                "--namespace",
                namespace,
                f"--from-file=init.sql={PROFILE_DIR / 'postgresql-init.sql'}",
                "--dry-run=client",
                "--output=yaml",
            ],
            text=True,
        )
        subprocess.run(
            ["kubectl", "apply", "--server-side", "--force-conflicts", "--filename", "-"],
            input=rendered,
            text=True,
            check=True,
        )

    for site in sites:
        namespace = shlex.quote(site.state_namespace)
        kubectl.exec_command_checked(
            f"kubectl wait --namespace {namespace} --for=condition=Ready cluster/postgresql kafka/kafka --timeout=900s"
        )
        kubectl.exec_command_checked(
            f"kubectl rollout status statefulset/valkey-owner statefulset/valkey-dr "
            f"--namespace {namespace} --timeout=300s"
        )
        kubectl.exec_command_checked(
            f"kubectl rollout status deployment/valkey-sentinel-witness --namespace {namespace} --timeout=300s"
        )
        reconcile_postgres_owner(kubectl, site)


def _postgres_primary_zone(kubectl: KubeCtl, site: Site) -> tuple[str, str] | None:
    """Return (primary, zone) once the current primary Pod is scheduled; else None while converging."""
    namespace = shlex.quote(site.state_namespace)
    primary = kubectl.exec_command_checked(
        f"kubectl get cluster/postgresql --namespace {namespace} --output jsonpath='{{.status.currentPrimary}}'"
    ).strip()
    if not primary:
        return None
    try:
        node = kubectl.exec_command_checked(
            f"kubectl get pod/{shlex.quote(primary)} --namespace {namespace} --output jsonpath='{{.spec.nodeName}}'"
        ).strip()
    except RuntimeError:
        # CNPG deletes and recreates the primary Pod as it promotes, so a lookup landing between
        # those two moments has found convergence rather than an error. It has to be caught here:
        # the unchecked call returns its stderr as the command's value, which then travels on as a
        # node name and fails the next lookup with that whole sentence quoted back.
        return None
    if not node:
        return None
    zone = kubectl.exec_command_checked(
        f"kubectl get node/{shlex.quote(node)} --output jsonpath='{{.metadata.labels.topology\\.kubernetes\\.io/zone}}'"
    ).strip()
    return primary, zone


def _await_postgres_primary(kubectl: KubeCtl, site: Site, attempts: int = 12) -> tuple[str, str] | None:
    """Poll until the primary Pod is scheduled, or give up.

    One lookup is not enough to conclude there is no primary. The cluster reports a primary before
    its Pod is scheduled, and recreates that Pod during promotion; on nodes that pull images over a
    network rather than from a local store, the gap is long enough to land in.
    """
    for _ in range(attempts):
        located = _postgres_primary_zone(kubectl, site)
        if located is not None:
            return located
        time.sleep(5)
    return None


def reconcile_postgres_owner(kubectl: KubeCtl, site: Site) -> None:
    """Ensure initial/failback PostgreSQL leadership returns to the owner zone."""
    namespace = shlex.quote(site.state_namespace)
    located = _await_postgres_primary(kubectl, site)
    if located is None:
        raise RuntimeError(f"{site.id} PostgreSQL has no scheduled current primary")
    primary, zone = located
    if zone == site.owner_zone:
        return
    # Fence the peer-zone primary so CNPG must promote the owner-zone instance. Recreated
    # peer pods keep the same name, so success is zone identity — not a primary rename.
    for attempt in range(3):
        located = _postgres_primary_zone(kubectl, site)
        if located is None:
            time.sleep(5)
            continue
        primary, zone = located
        if zone == site.owner_zone:
            return
        kubectl.exec_command_checked(
            f"kubectl delete job/postgres-owner-failback --namespace {namespace} --ignore-not-found"
        )
        apply_resources(postgres_failback_manifests(site, primary))
        kubectl.exec_command_checked(
            f"kubectl wait --namespace {namespace} --for=condition=Complete job/postgres-owner-failback --timeout=120s"
        )
        for _ in range(36):
            located = _postgres_primary_zone(kubectl, site)
            if located is not None and located[1] == site.owner_zone:
                return
            time.sleep(5)
        if attempt == 2:
            break
    located = _postgres_primary_zone(kubectl, site)
    detail = f"{located[0]} in zone {located[1]}" if located else "no scheduled primary"
    raise RuntimeError(f"{site.id} PostgreSQL did not fail back to {site.owner_zone} ({detail})")


def deploy_app_stack(kubectl: KubeCtl, site: Site, role: str, chart: dict[str, str], pin: dict[str, str]) -> None:
    namespace = site.active_namespace if role == "active" else site.dr_namespace
    release = f"astronomy-{site.id}-{role}"
    apply_resources(app_namespace_manifests(site, namespace, role))
    with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml") as dynamic_values:
        yaml.safe_dump(app_values(site, role), dynamic_values, sort_keys=False)
        dynamic_values.flush()
        command = [
            "helm",
            "upgrade",
            "--install",
            release,
            resolve_chart(chart["chart_path"], chart["version"]),
            "--namespace",
            namespace,
            "--version",
            chart["version"],
            "--values",
            str(PROFILE_DIR / "values-two-zone.yaml"),
            "--values",
            str(PROFILE_DIR / "values-pipeline.yaml"),
            "--values",
            dynamic_values.name,
            # --set-string, not --set: the tag is a short commit SHA, and an all-numeric one
            # (22814263) is parsed as a number and rejected by the chart's schema, which wants a
            # string. Whether a deploy works would otherwise depend on the commit having a letter
            # in its first eight hex digits.
            "--set-string",
            f"default.image.repository={pin['image_repository']}",
            "--set-string",
            f"default.image.tag={pin['image_tag']}",
        ]
        if helm_major_version() >= 4:
            command.append("--force-conflicts")
        subprocess.run(command, check=True)
    # After Helm, never before it. The chart owns a ConfigMap of this name, and Helm refuses to
    # adopt one that already exists without its ownership metadata — so writing the corpus first
    # fails every install into a namespace that has never held the release.
    apply_flagd_corpus(namespace)
    if role == "dr":
        kubectl.exec_command_checked(
            f"kubectl scale deployment {' '.join(DR_CONSUMERS)} --namespace {shlex.quote(namespace)} --replicas=0"
        )
    patch_profile(kubectl, namespace)
    wait_for_app_rollout(kubectl, namespace)


def remove_legacy_profile() -> None:
    subprocess.run(
        ["helm", "uninstall", "astronomy-shop", "--namespace", "astronomy-shop"],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    subprocess.run(
        ["kubectl", "delete", "namespace", "astronomy-shop", "--ignore-not-found", "--wait=true"],
        check=True,
    )


def deploy_router(kubectl: KubeCtl) -> None:
    inventory = load_inventory()
    # quiet.sh may leave a tcpSocket probe; remove it so SSA can install the HTTP probe.
    subprocess.run(
        [
            "kubectl",
            "patch",
            "deployment/mirage-site-router",
            "--namespace",
            inventory.routing_namespace,
            "--type=json",
            "--patch",
            '[{"op":"remove","path":"/spec/template/spec/containers/0/readinessProbe"}]',
        ],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    apply_resources(router_manifests(inventory))
    namespace = shlex.quote(inventory.routing_namespace)
    kubectl.exec_command_checked(
        f"kubectl rollout status deployment/mirage-site-router deployment/load-generator "
        f"--namespace {namespace} --timeout=300s"
    )
    kubectl.exec_command_checked(
        f"kubectl rollout status deployment --selector app.kubernetes.io/name=site-failover-controller "
        f"--namespace {namespace} --timeout=300s"
    )


class MirageAstronomyShop(AstronomyShop):
    """Deploy every site domain from the pinned MIRAGE profile."""

    def __init__(self) -> None:
        # Skip the vendored constructor so this profile, not its stripped local metadata, is authoritative.
        Application.__init__(self, str(METADATA))
        self.load_app_json()
        self.kubectl = KubeCtl()

    def deploy(self) -> None:
        pin = load_image_pin()
        Helm.add_repo("open-telemetry", CHART_REPOSITORY)
        Helm.add_repo("cnpg", CNPG_REPOSITORY)
        Helm.add_repo("strimzi", STRIMZI_REPOSITORY)
        Helm.repo_update()
        inventory = load_inventory()
        remove_legacy_profile()
        install_operator("cnpg", "cnpg/cloudnative-pg", "0.29.0", CNPG_NAMESPACE, [])
        install_operator(
            "strimzi",
            "strimzi/strimzi-kafka-operator",
            "1.1.0",
            STRIMZI_NAMESPACE,
            ["--set", "watchAnyNamespace=true"],
        )
        deploy_stateful_tier(self.kubectl, inventory.sites)
        for site in inventory.sites:
            deploy_app_stack(self.kubectl, site, "active", self.helm_configs, pin)
            deploy_app_stack(self.kubectl, site, "dr", self.helm_configs, pin)
        deploy_router(self.kubectl)

    def reset_site(self, site_id: str, role: str = "active") -> None:
        """Return one site's stack to the pin: the profile's manifests re-applied, the chart upgraded.

        The harness reverts what it injected, not what an agent changed, and an agent's rollback can
        land on a ReplicaSet revision a fault left behind. Between storm runs the runner calls this
        for the site the episode ran on; Helm rewrites every Deployment, Service and ConfigMap the
        chart and the profile own back to the pinned rendering, and rolls only what differs.
        """
        pin = load_image_pin()
        Helm.add_repo("open-telemetry", CHART_REPOSITORY)
        Helm.repo_update()
        site = next((site for site in load_inventory().sites if site.id == site_id), None)
        if site is None:
            raise SystemExit(f"no site {site_id!r} in sites.json")
        deploy_app_stack(self.kubectl, site, role, self.helm_configs, pin)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="deploy the MIRAGE Astronomy Shop profile, or reset one site to its pin"
    )
    parser.add_argument("--site", help="reset this site's stack to the pin instead of deploying everything (z-a, z-b)")
    parser.add_argument("--role", choices=("active", "dr"), default="active", help="which stack of --site to reset")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    app = MirageAstronomyShop()
    if args.site:
        app.reset_site(args.site, args.role)
    else:
        app.deploy()


if __name__ == "__main__":
    main()
