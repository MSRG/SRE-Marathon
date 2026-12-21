"""Resolve application source profiles for inspection, builds, and repairs."""

from __future__ import annotations

import io
import json
import logging
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from faults.app_inventory import inventory
from harness import source_tree
from harness.errors import HarnessError
from harness.image_builder import BUILDABLE_SERVICES, IMAGE_PIN

logger = logging.getLogger("marathon.harness.app_source")

ONLINE_BOUTIQUE = "online-boutique"
TRAIN_TICKET = "train-ticket"
ONLINE_BOUTIQUE_PIN = source_tree.REPO_ROOT / "envs" / "apps" / ONLINE_BOUTIQUE / "image-pin.json"
TRAIN_TICKET_PIN = source_tree.REPO_ROOT / "envs" / "apps" / TRAIN_TICKET / "image-pin.json"

WORKLOAD_SERVICES = frozenset({"loadgenerator"})
"""Pinned and built like a service, but the workload and not a service under test."""
WITHOUT_SOURCE = frozenset({"locust", "mysql", "nacos", "rabbitmq"})
"""Train Ticket workloads that run an upstream image this repository holds no source for."""
ONLINE_BOUTIQUE_BUILD_CONTEXTS = {"cartservice": "src/cartservice/src"}
"""The one Dockerfile a level down."""


class AppSourceError(HarnessError):
    """The source an application's tools act on is not available, or the namespace has none."""


@dataclass(frozen=True)
class AppSource:
    """One application's source, as the source tools need to know it."""

    app: str
    root: Path
    """The source tree: a checkout or an export, as `source_tree` reads them."""
    root_env: str
    """The variable that moves the tree, named in the error a missing one raises."""
    subdir: str
    """The path inside the tree that holds this application; empty when the tree is the application."""
    pinned_commit: str | None
    """The commit an agent reads."""
    services: tuple[str, ...]
    """What every source tool offers and accepts in this application."""
    writable: bool
    """Whether the patch tools work: only an application whose images this repository builds."""
    services_dir: str = "src"
    """Where a service's directory sits under the application: `src/<service>`, or `<service>`."""
    image_repository: str = ""
    build: Literal["compose", "dockerfile", "none"] = "none"
    """`compose` builds one service of the application's Compose file, which also names its image."""
    serving_container: str | None = None
    """The container a rollout points at the new image."""
    build_contexts: dict[str, str] = field(default_factory=dict)

    def image(self, service: str, version: str) -> str:
        """The name a built image carries, in the form the application's own deploy renders."""
        if self.build == "compose":
            return f"{self.image_repository}:{version}-{service}"
        return f"{self.image_repository}/{service}:{version}"

    def container(self, service: str) -> str:
        return self.serving_container or service

    def build_context(self, service: str) -> str:
        return self.build_contexts.get(service, f"src/{service}")

    def application_dir(self, tree_root: Path) -> Path:
        """This application's directory inside a tree rooted at ``tree_root``."""
        return tree_root / self.subdir if self.subdir else tree_root

    def tree(self) -> source_tree.SourceTree:
        """The tree resolved, and refused when a pinned application's tree is at another commit."""
        try:
            resolved = source_tree.resolve(self.root, scope=self.subdir or ".")
        except source_tree.SourceTreeError as exc:
            raise AppSourceError(f"{exc}; set {self.root_env}") from exc
        if self.pinned_commit and resolved.commit != self.pinned_commit:
            raise AppSourceError(
                f"{self.root} is at {resolved.short}, but the {self.app} image pin names "
                f"{self.pinned_commit[:8]}: the tools act only on the source the cluster runs"
            )
        return resolved

    def require_service(self, service: str) -> None:
        if service not in self.services:
            raise ValueError(f"service must be one of: {', '.join(self.services)}")


@dataclass
class SourceView:
    """Where an agent reads one application's source from, for one episode."""

    profile: AppSource
    _root: Path | None = field(default=None, init=False, repr=False)
    _export: tempfile.TemporaryDirectory[str] | None = field(default=None, init=False, repr=False)

    def service_root(self, service: str) -> Path:
        self.profile.require_service(service)
        root = self.profile.application_dir(self.root())
        root = root / self.profile.services_dir / service if self.profile.services_dir else root / service
        if not root.is_dir():
            raise AppSourceError(f"source directory for {service} does not exist in {self.profile.app}")
        return root.resolve()

    def root(self) -> Path:
        """The tree root the reads go to: the tree itself, or its archive at the pinned commit."""
        if self._root is None:
            tree = self.profile.tree()
            archived = self.profile.pinned_commit is not None and tree.is_git
            self._root = self._archive(tree) if archived else tree.path
        return self._root

    def _archive(self, tree: source_tree.SourceTree) -> Path:
        subdir = self.profile.subdir or "."
        export = tempfile.TemporaryDirectory(prefix=f"{self.profile.app}-{tree.short}-")
        try:
            archive = subprocess.run(
                ["git", "-C", str(tree.path), "archive", tree.commit, subdir],
                check=True,
                capture_output=True,
            ).stdout
            with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
                tar.extractall(export.name, filter="data")
        except (subprocess.CalledProcessError, tarfile.TarError) as exc:
            export.cleanup()
            raise AppSourceError(f"cannot export {subdir} at {tree.short} from {tree.path}: {exc}") from exc
        logger.info("exported %s at %s for reading", self.profile.app, tree.short)
        self._export = export
        return Path(export.name)

    def close(self) -> None:
        if self._export is not None:
            self._export.cleanup()
            self._export = None
        self._root = None


def _pin(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AppSourceError(f"cannot read the image pin at {path}: {exc}") from exc


def _astronomy_shop() -> AppSource:
    return AppSource(
        app="core-app",
        root=source_tree.astronomy_source().resolve(),
        root_env="MIRAGE_FORK_REPO",
        subdir="",
        pinned_commit=None,
        services=BUILDABLE_SERVICES,
        writable=True,
        image_repository=str(_pin(IMAGE_PIN)["image_repository"]),
        build="compose",
    )


def _online_boutique() -> AppSource:
    pin = _pin(ONLINE_BOUTIQUE_PIN)
    return AppSource(
        app=ONLINE_BOUTIQUE,
        root=source_tree.services_source().resolve(),
        root_env="MIRAGE_SERVICES_REPO",
        subdir=str(pin["source_subdir"]),
        pinned_commit=str(pin["source_commit"]),
        services=tuple(service for service in pin["services"] if service not in WORKLOAD_SERVICES),
        writable=True,
        image_repository=str(pin["image_repository"]),
        build="dockerfile",
        serving_container="server",
        build_contexts=dict(ONLINE_BOUTIQUE_BUILD_CONTEXTS),
    )


def _train_ticket(namespace: str) -> AppSource:
    pin = _pin(TRAIN_TICKET_PIN)
    return AppSource(
        app=TRAIN_TICKET,
        root=source_tree.services_source().resolve(),
        root_env="MIRAGE_SERVICES_REPO",
        subdir=TRAIN_TICKET,
        pinned_commit=str(pin["source_commit"]),
        services=tuple(sorted(set(inventory(namespace).services) - WITHOUT_SOURCE)),
        writable=False,
        services_dir="",
    )


def for_namespace(namespace: str) -> AppSource:
    """The source profile of the application running in ``namespace``, built without touching a tree."""
    try:
        if namespace == "astronomy-shop" or namespace.startswith("astronomy-shop-"):
            return _astronomy_shop()
        try:
            application = inventory(namespace).app
        except ValueError:
            application = None
        if application == ONLINE_BOUTIQUE:
            return _online_boutique()
        if application == TRAIN_TICKET:
            return _train_ticket(namespace)
    except KeyError as exc:
        raise AppSourceError(f"the image pin for {namespace} lacks {exc}") from exc
    raise AppSourceError(f"no source is readable for namespace {namespace!r}")


def roster_source(namespace: str) -> tuple[str, tuple[str, ...]]:
    """What the roster publishes for the source tools: the application's name and its services."""
    try:
        profile = for_namespace(namespace)
    except AppSourceError as exc:
        logger.info("no source tools for this episode: %s", exc)
        return namespace, ()
    return profile.app, profile.services
