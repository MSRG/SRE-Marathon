"""Build the core-app service images from the astronomy-shop fork and publish them to a cluster.

The fork — not the upstream chart's published images — is the source of the Astronomy Shop
services, because it carries the seeded RCA defects and their feature flags. The image tag is the
fork commit, so a different commit is a different tag and a different pin; a dirty fork tree is
refused unless `--allow-dirty` is passed, since the tag would otherwise claim a provenance the
images do not have.

Two ways to get the built images onto nodes. `kind load` copies them into a local kind cluster's
nodes and is the default. `--registry HOST` instead names a registry the nodes pull from, which is
the only option on a cluster whose nodes are real machines rather than containers on this host.
The registry becomes part of the image reference, so it is recorded in the pin and `deploy.py`
needs no knowledge of which path was used.

Writes `image-pin.json` (the provenance record `deploy.py` reads) and syncs the fork's flagd
corpus into `flagd/`, which the upstream chart's bundled corpus would otherwise silently replace.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

PROFILE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PROFILE_DIR.parents[2]
sys.path.insert(0, str(REPO_ROOT))
from harness import source_tree  # noqa: E402 — a checkout or an export, see its docstring

DEFAULT_FORK = source_tree.ASTRONOMY_SOURCE
IMAGE_PIN = PROFILE_DIR / "image-pin.json"
BUILD_PARALLELISM = 4
"""How many of the 19 services Compose builds at once. Matches the fork's buildkit max-parallelism.

Building all 19 at once fails on a small host with `context deadline exceeded`.
"""
FLAGD_DIR = PROFILE_DIR / "flagd"
FLAGD_FILE = "demo.flagd.json"
CLUSTER = "mirage"
IMAGE_REPOSITORY = "mirage/demo"

# The chart components that resolve to the default (fork-built) image. `flagd`, `postgresql`, and
# `valkey-cart` carry chart imageOverrides to upstream images and are deliberately not built here.
SERVICES = (
    "accounting",
    "ad",
    "cart",
    "checkout",
    "currency",
    "email",
    "fraud-detection",
    "frontend",
    "frontend-proxy",
    "image-provider",
    "kafka",
    "llm",
    "load-generator",
    "payment",
    "product-catalog",
    "product-reviews",
    "quote",
    "recommendation",
    "shipping",
)


class BuildError(RuntimeError):
    """A fork-image build or load step failed."""


@dataclass(frozen=True)
class ForkSource:
    """The fork checkout the images are built from."""

    path: Path
    commit: str
    dirty: bool | None
    source_commit: str = ""

    @property
    def tag(self) -> str:
        return self.commit if self.dirty is False else f"{self.commit}-dirty"


def resolve_fork(path: Path) -> ForkSource:
    """Read the fork's commit and worktree cleanliness; the tag is derived from both."""
    try:
        tree = source_tree.resolve(path)
    except source_tree.SourceTreeError as exc:
        raise BuildError(f"{exc} — or set MIRAGE_FORK_REPO / pass --fork") from exc
    return ForkSource(path, tree.short, tree.dirty, tree.commit)


def repository_for(registry: str) -> str:
    """The image repository the build writes and the pin records.

    A registry host belongs in the image reference itself, so that every consumer — compose at
    build time, the pin, and the chart at deploy time — names the same image without any of them
    having to know a registry exists.
    """
    return f"{registry}/{IMAGE_REPOSITORY}" if registry else IMAGE_REPOSITORY


def compose_env(fork: ForkSource, repository: str) -> dict[str, str]:
    """Compose reads the tag from DEMO_VERSION; shell values win over the fork's .env files."""
    return {
        # The parallelism bound comes first so an operator can still raise it from the shell.
        "COMPOSE_PARALLEL_LIMIT": str(BUILD_PARALLELISM),
        **os.environ,
        "IMAGE_NAME": repository,
        "DEMO_VERSION": fork.tag,
        "IMAGE_VERSION": fork.tag,
    }


def build(fork: ForkSource, repository: str) -> None:
    env_files = [arg for name in (".env", ".env.override") for arg in ("--env-file", name)]
    build_args: list[str] = []
    # The fork's Makefile applies this pair on darwin/arm64 (JDK-8345296); mirrored here so the
    # build does not depend on which entry point the caller used.
    if (fork.path / ".env.arm64").is_file() and os.uname().machine == "arm64":
        env_files += ["--env-file", ".env.arm64"]
        build_args += ["--build-arg=_JAVA_OPTIONS=-XX:UseSVE=0"]

    subprocess.run(
        ["docker", "compose", *env_files, "build", *build_args, *SERVICES],
        cwd=fork.path,
        env=compose_env(fork, repository),
        check=True,
    )


def image_names(tag: str, repository: str) -> list[str]:
    return [f"{repository}:{tag}-{service}" for service in SERVICES]


def worker_nodes(cluster: str = CLUSTER) -> list[str]:
    """Nodes that can actually run app pods.

    kind copies every layer to every node it is given, so including the control-plane costs a
    fifth of the disk and time of each load for images it can never run: it carries the
    `node-role.kubernetes.io/control-plane` taint and no workload tolerates it.
    """
    output = subprocess.check_output(["kind", "get", "nodes", "--name", cluster], text=True)
    return [node for node in output.split() if "control-plane" not in node]


def load_into_kind(tag: str, services: tuple[str, ...] = SERVICES, cluster: str = CLUSTER) -> None:
    """kind nodes cannot reach the host daemon, so images are loaded explicitly. Loading copies
    every layer to each node, which dominates upgrade time — hence the selective callers."""
    if not services:
        print("no image content changed — nothing to load")
        return
    names = [f"{IMAGE_REPOSITORY}:{tag}-{service}" for service in services]
    nodes = worker_nodes(cluster)
    subprocess.run(["kind", "load", "docker-image", "--name", cluster, "--nodes", ",".join(nodes), *names], check=True)


def push_to_registry(tag: str, services: tuple[str, ...], repository: str) -> None:
    """Publish to the registry the cluster's nodes pull from.

    The counterpart to `load_into_kind` for a cluster this host cannot copy layers into. Pushing is
    per service rather than one invocation, so a failure names the image it failed on.
    """
    if not services:
        print("no image content changed — nothing to push")
        return
    for service in services:
        subprocess.run(["docker", "push", f"{repository}:{tag}-{service}"], check=True)


def changed_services(tag: str, repository: str) -> tuple[str, ...]:
    """Services whose built image content differs from the current pin. Compares image IDs rather
    than git paths, so a shared-dependency rebuild is caught and a no-op retag is not."""
    if not IMAGE_PIN.is_file():
        return SERVICES
    previous = json.loads(IMAGE_PIN.read_text()).get("image_ids", {})
    current = image_digests(tag, repository)
    return tuple(service for service in SERVICES if previous.get(service) != current[service])


def image_digests(tag: str, repository: str) -> dict[str, str]:
    output = subprocess.check_output(
        ["docker", "image", "inspect", "--format", "{{.RepoTags}} {{.Id}}", *image_names(tag, repository)],
        text=True,
    )
    return dict(zip(SERVICES, (line.rsplit(" ", 1)[1] for line in output.strip().splitlines()), strict=True))


def pin_already_publishes(repository: str, tag: str) -> bool:
    """Whether the current pin already claims this exact repository and tag as published."""
    if not IMAGE_PIN.is_file():
        return False
    pin = json.loads(IMAGE_PIN.read_text())
    return pin.get("image_repository") == repository and pin.get("image_tag") == tag


def sync_flagd_corpus(fork: ForkSource) -> None:
    """The chart builds its flagd ConfigMap from its own bundled corpus, which lacks the fork's
    injection flags; deploy.py mounts this copy instead."""
    source = fork.path / "src" / "flagd" / FLAGD_FILE
    if not source.is_file():
        raise BuildError(f"fork flagd corpus not found at {source}")
    FLAGD_DIR.mkdir(exist_ok=True)
    shutil.copyfile(source, FLAGD_DIR / FLAGD_FILE)


def write_pin(fork: ForkSource, repository: str) -> None:
    flags = json.loads((FLAGD_DIR / FLAGD_FILE).read_text())["flags"]
    IMAGE_PIN.write_text(
        json.dumps(
            {
                "_comment": "Generated by build_images.py — do not hand-edit.",
                # Keep local remotes and account names out of the published pin.
                "source_repository": "astronomy-shop",
                "source_commit": fork.source_commit,
                "source_dirty": fork.dirty is not False,
                "image_repository": repository,
                "image_tag": fork.tag,
                "services": list(SERVICES),
                "flagd_flags": sorted(flags),
                "image_ids": image_digests(fork.tag, repository),
            },
            indent=2,
        )
        + "\n"
    )


def load_pinned() -> str:
    """Reload the already-pinned images into a freshly created cluster. kind loses every loaded
    image when the cluster is deleted, but the pin and the host daemon still hold them.

    Registry-published images need no such step: they outlive the cluster, so a pin that names a
    registry reports that and does nothing.
    """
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
    parser.add_argument("--fork", type=Path, default=Path(os.environ.get("MIRAGE_FORK_REPO", DEFAULT_FORK)))
    parser.add_argument("--allow-dirty", action="store_true", help="tag a dirty worktree as <commit>-dirty")
    parser.add_argument(
        "--load-only",
        action="store_true",
        help="skip the build and re-load the already-pinned images (after a cluster recreate)",
    )
    parser.add_argument(
        "--skip-build",
        action="store_true",
        help="images for this fork state already exist locally: load, sync, and re-pin without rebuilding",
    )
    parser.add_argument(
        "--load-all",
        action="store_true",
        help="load every image, not just the ones whose content changed since the pin",
    )
    parser.add_argument(
        "--registry",
        default=os.environ.get("MIRAGE_REGISTRY", ""),
        help="registry host the cluster's nodes pull from; images are pushed there instead of `kind load`",
    )
    parser.add_argument(
        "--republish",
        action="store_true",
        help="rebuild and overwrite images already published at the pinned repository and tag",
    )
    args = parser.parse_args()

    if args.load_only:
        print(f"pinned images at tag {load_pinned()}")
        return

    repository = repository_for(args.registry)
    fork = resolve_fork(args.fork.resolve())
    if fork.dirty is not False and not args.allow_dirty:
        state = "has no SOURCE_TREE fingerprint" if fork.dirty is None else "is dirty"
        raise BuildError(f"fork worktree at {fork.path} {state} — commit it or pass --allow-dirty")

    if not args.skip_build:
        # The tag is only the fork commit, so a rebuild at the *pinned* commit republishes different
        # bytes under a reference the cluster treats as settled: base images re-resolve between
        # builds, and this host need not share the nodes' architecture — the 56e26d87 pin was built
        # on the amd64 k8s-client, while the development laptop is darwin/arm64 and would push
        # images no node can run. Same refusal as the dirty-worktree one above, for the same reason.
        if args.registry and pin_already_publishes(repository, fork.tag) and not args.republish:
            raise BuildError(
                f"{repository}:{fork.tag}-* is already the published pin — rebuilding would replace "
                "it in the registry the cluster pulls from. Build at a new fork commit, or pass "
                "--republish."
            )
        build(fork, repository)
    changed = SERVICES if args.load_all else changed_services(fork.tag, repository)
    if args.registry:
        push_to_registry(fork.tag, changed, repository)
    else:
        load_into_kind(fork.tag, changed)
    sync_flagd_corpus(fork)
    write_pin(fork, repository)
    print(
        f"pinned {repository}:{fork.tag}-* ({len(SERVICES)} services, "
        f"{len(changed)} published: {', '.join(changed) or 'none'}) — pin: {IMAGE_PIN}"
    )


if __name__ == "__main__":
    main()
