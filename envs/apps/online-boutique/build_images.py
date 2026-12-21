"""Build the Online Boutique service images from the services monorepo and publish them to a cluster.

The images come from `online-boutique/` in SRE-Marathon-services — the pinned upstream
snapshot plus the benchmark's instrumentation — never from the chart's published upstream images,
which carry no metrics pipeline. The image tag is the monorepo commit, so a different commit is a
different tag and a different pin; a tree with uncommitted Online Boutique changes is refused
unless `--allow-dirty` is passed, since the tag would otherwise claim a provenance the images do
not have.

`kind load` copies the images into the local kind cluster's worker nodes by default. `--registry
HOST` instead names a registry the nodes pull from, and the registry becomes part of the image
reference the pin records, so `deploy.py` needs no knowledge of which path was used.
`--build-only` builds and pins without loading, for a host whose kind cluster is busy — loading
eleven images is the I/O-heavy step, and `--load-only` copies the pinned images in later. Writes
`image-pin.json`, the provenance record `deploy.py` reads: the monorepo commit, the chart's tree
hash at that commit (the chart pin and the image pin are one SHA), and every image id.
"""

import argparse
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

PROFILE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PROFILE_DIR.parents[2]
sys.path.insert(0, str(REPO_ROOT))
from harness import source_tree  # noqa: E402 — a checkout or an export, see its docstring

DEFAULT_FORK = source_tree.SERVICES_SOURCE
APP_SUBDIR = "online-boutique"
IMAGE_PIN = PROFILE_DIR / "image-pin.json"
CLUSTER = "mirage"
IMAGE_REPOSITORY = "mirage/online-boutique"

# Every chart workload with a Dockerfile under src/. redis-cart keeps the chart's digest-pinned
# upstream image and is deliberately not built here.
SERVICES = (
    "adservice",
    "cartservice",
    "checkoutservice",
    "currencyservice",
    "emailservice",
    "frontend",
    "loadgenerator",
    "paymentservice",
    "productcatalogservice",
    "recommendationservice",
    "shippingservice",
)
# The one service whose Dockerfile sits a level down.
BUILD_CONTEXTS = {"cartservice": "src/cartservice/src"}


class BuildError(RuntimeError):
    """An image build, load, or pin step failed."""


@dataclass(frozen=True)
class ForkSource:
    """The monorepo checkout the images are built from."""

    path: Path
    commit: str
    dirty: bool | None
    source_commit: str = ""

    @property
    def app_dir(self) -> Path:
        return self.path / APP_SUBDIR

    @property
    def tag(self) -> str:
        return self.commit if self.dirty is False else f"{self.commit}-dirty"

    @property
    def tree(self) -> source_tree.SourceTree:
        return source_tree.SourceTree(self.path, self.source_commit, self.dirty, (self.path / ".git").exists())


def resolve_fork(path: Path) -> ForkSource:
    """Read the monorepo commit and whether the Online Boutique tree has uncommitted changes."""
    try:
        tree = source_tree.resolve(path, scope=APP_SUBDIR)
    except source_tree.SourceTreeError as exc:
        raise BuildError(f"{exc} — or set MIRAGE_SERVICES_REPO / pass --fork") from exc
    return ForkSource(path, tree.short, tree.dirty, tree.commit)


def repository_for(registry: str) -> str:
    """The image repository the build writes and the pin records; a registry host is part of it."""
    return f"{registry}/{IMAGE_REPOSITORY}" if registry else IMAGE_REPOSITORY


def image_name(service: str, tag: str, repository: str) -> str:
    """The chart renders `<repository>/<service>:<tag>`, so the build tags images the same way."""
    return f"{repository}/{service}:{tag}"


def image_names(tag: str, repository: str, services: tuple[str, ...] = SERVICES) -> list[str]:
    return [image_name(service, tag, repository) for service in services]


def build_context(service: str) -> str:
    return BUILD_CONTEXTS.get(service, f"src/{service}")


def build(fork: ForkSource, repository: str) -> None:
    for service in SERVICES:
        subprocess.run(
            ["docker", "build", "--tag", image_name(service, fork.tag, repository), build_context(service)],
            cwd=fork.app_dir,
            check=True,
        )


def worker_nodes(cluster: str = CLUSTER) -> list[str]:
    """Nodes that can run app pods; the control plane is tainted and would only cost load time."""
    output = subprocess.check_output(["kind", "get", "nodes", "--name", cluster], text=True)
    return [node for node in output.split() if "control-plane" not in node]


def load_into_kind(tag: str, services: tuple[str, ...] = SERVICES, cluster: str = CLUSTER) -> None:
    """kind nodes cannot reach the host daemon, so images are copied in explicitly."""
    if not services:
        print("no image content changed — nothing to load")
        return
    nodes = worker_nodes(cluster)
    subprocess.run(
        ["kind", "load", "docker-image", "--name", cluster, "--nodes", ",".join(nodes)]
        + image_names(tag, IMAGE_REPOSITORY, services),
        check=True,
    )


def push_to_registry(tag: str, services: tuple[str, ...], repository: str) -> None:
    if not services:
        print("no image content changed — nothing to push")
        return
    for service in services:
        subprocess.run(["docker", "push", image_name(service, tag, repository)], check=True)


def image_digests(tag: str, repository: str) -> dict[str, str]:
    output = subprocess.check_output(
        ["docker", "image", "inspect", "--format", "{{.Id}}", *image_names(tag, repository)], text=True
    )
    return dict(zip(SERVICES, output.split(), strict=True))


def changed_services(tag: str, repository: str) -> tuple[str, ...]:
    """Services the cluster does not yet hold under this tag.

    Every image is named by the monorepo commit, so a new commit renames all eleven even when only
    one changed: the nodes need every name, or the chart's unchanged services pull nothing.
    Under an unchanged tag, only the images whose content differs from the pin need copying.
    """
    if not IMAGE_PIN.is_file():
        return SERVICES
    pin = json.loads(IMAGE_PIN.read_text())
    if pin.get("image_tag") != tag:
        return SERVICES
    previous = pin.get("image_ids", {})
    current = image_digests(tag, repository)
    return tuple(service for service in SERVICES if previous.get(service) != current[service])


def chart_pin(fork: ForkSource) -> dict[str, str]:
    """The chart as the images know it: its git tree hash at HEAD and the version it declares."""
    chart = yaml.safe_load((fork.app_dir / "helm-chart" / "Chart.yaml").read_text())
    return {
        "chart_tree": source_tree.tree_hash(fork.tree, f"{APP_SUBDIR}/helm-chart"),
        "chart_version": chart["version"],
    }


def pin_payload(
    fork: ForkSource, repository: str, chart: dict[str, str], image_ids: dict[str, str]
) -> dict[str, object]:
    return {
        "_comment": "Generated by build_images.py — do not hand-edit.",
        # Keep local remotes and account names out of the published pin.
        "source_repository": "SRE-Marathon-services",
        "source_commit": fork.source_commit,
        "source_subdir": APP_SUBDIR,
        "source_dirty": fork.dirty is not False,
        "image_repository": repository,
        "image_tag": fork.tag,
        **chart,
        "services": list(SERVICES),
        "image_ids": image_ids,
    }


def write_pin(fork: ForkSource, repository: str) -> None:
    payload = pin_payload(fork, repository, chart_pin(fork), image_digests(fork.tag, repository))
    IMAGE_PIN.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")


def load_pinned() -> str:
    """Reload the already-pinned images into a freshly created cluster; a registry pin needs nothing."""
    if not IMAGE_PIN.is_file():
        raise BuildError(f"{IMAGE_PIN} not found — run without --load-only to build first")
    pin = json.loads(IMAGE_PIN.read_text())
    tag = pin["image_tag"]
    if pin["image_repository"] != IMAGE_REPOSITORY:
        print(f"pin names registry repository {pin['image_repository']} — nodes pull, nothing to load")
        return tag
    load_into_kind(tag)
    return tag


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fork", type=Path, default=Path(os.environ.get("MIRAGE_SERVICES_REPO", DEFAULT_FORK)))
    parser.add_argument("--allow-dirty", action="store_true", help="tag a dirty Online Boutique tree as <commit>-dirty")
    parser.add_argument("--load-only", action="store_true", help="skip the build; re-load the pinned images")
    parser.add_argument(
        "--skip-build", action="store_true", help="images for this commit exist locally: load and re-pin"
    )
    parser.add_argument("--load-all", action="store_true", help="load every image, not only the changed ones")
    parser.add_argument("--build-only", action="store_true", help="build and pin; load later with --load-only")
    parser.add_argument(
        "--registry", default=os.environ.get("MIRAGE_REGISTRY", ""), help="registry the nodes pull from"
    )
    args = parser.parse_args()

    if args.load_only:
        print(f"loaded pinned images ({load_pinned()})")
        return
    fork = resolve_fork(args.fork)
    if fork.dirty is not False and not args.allow_dirty:
        state = "has no SOURCE_TREE fingerprint" if fork.dirty is None else "has uncommitted changes"
        raise BuildError(f"{fork.app_dir} {state} — commit them or pass --allow-dirty")
    repository = repository_for(args.registry)
    if not args.skip_build:
        build(fork, repository)
    services = SERVICES if args.load_all else changed_services(fork.tag, repository)
    if args.build_only:
        services = ()
    elif args.registry:
        push_to_registry(fork.tag, services, repository)
    else:
        load_into_kind(fork.tag, services)
    write_pin(fork, repository)
    print(f"pinned {len(SERVICES)} images at {repository}/*:{fork.tag} ({len(services)} published)")


if __name__ == "__main__":
    main()
