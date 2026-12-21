"""Build service images using application-specific source profiles."""

from __future__ import annotations

import logging
import os
import platform
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from harness import source_tree
from harness.errors import HarnessError

if TYPE_CHECKING:
    from harness.app_source import AppSource

logger = logging.getLogger("marathon.harness.image_builder")

REPO_ROOT = Path(__file__).resolve().parent.parent
PROFILE_DIR = REPO_ROOT / "envs" / "apps" / "astronomy-shop"
IMAGE_PIN = PROFILE_DIR / "image-pin.json"
DEFAULT_FORK = source_tree.ASTRONOMY_SOURCE
BUILD_TIMEOUT_S = 12 * 60

BUILDABLE_SERVICES = (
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


class ImageBuildError(HarnessError):
    """A configured source checkout or Docker build could not produce an image."""


@dataclass(frozen=True)
class ServiceImageBuilder:
    source: Path
    """A tree holding the profile's application: its checkout or export, or an incident's clone."""
    profile: AppSource
    timeout_s: float = BUILD_TIMEOUT_S

    def build(self, service: str, *, allow_dirty: bool = False, version: str | None = None) -> dict:
        """Build one service the way its application is built, and return the local image's identity."""
        self.profile.require_service(service)
        if self.profile.build == "none":
            raise ImageBuildError(f"{self.profile.app} images are not built here; its source is read-only")
        try:
            tree = source_tree.resolve(self.source, scope=self.profile.subdir or ".")
        except source_tree.SourceTreeError as exc:
            raise ImageBuildError(f"{exc}; set {self.profile.root_env}") from exc

        commit = tree.commit
        if tree.dirty is not False and not allow_dirty:
            if tree.dirty is None:
                raise ImageBuildError(
                    f"source export at {self.source} has no {source_tree.SOURCE_TREE_FILE}; "
                    "refusing to treat an unverified export as clean"
                )
            raise ImageBuildError(f"source worktree at {self.source} is dirty; commit or discard its changes first")

        image_version = version or commit[:8]
        image = self.profile.image(service, image_version)
        cwd = self.profile.application_dir(self.source)
        if self.profile.build == "dockerfile":
            command = ["docker", "build", "--tag", image, self.profile.build_context(service)]
            environment = dict(os.environ)
        else:
            command, environment = self._compose_build(service, image_version, cwd)
        logger.info("building service image %s from %s", image, cwd)
        try:
            completed = subprocess.run(
                command,
                cwd=cwd,
                env=environment,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=self.timeout_s,
                check=False,
            )
        except FileNotFoundError as exc:
            raise ImageBuildError("docker is not installed") from exc
        except subprocess.TimeoutExpired as exc:
            raise ImageBuildError(f"building {service} exceeded {self.timeout_s:g} seconds") from exc
        if completed.returncode:
            what = " ".join(command[:2])
            logger.error("%s failed for %s:\n%s", what, service, _tail(completed.stderr))
            raise ImageBuildError(f"{what} failed for {service} (exit {completed.returncode})")

        image_id = self._image_id(image)
        return {
            "service": service,
            "image": image,
            "image_id": image_id,
            "source_commit": commit,
        }

    def _compose_build(self, service: str, image_version: str, cwd: Path) -> tuple[list[str], dict[str, str]]:
        env_files = [arg for name in (".env", ".env.override") for arg in ("--env-file", name)]
        build_args: list[str] = []
        if platform.machine() == "arm64" and (cwd / ".env.arm64").is_file():
            env_files += ["--env-file", ".env.arm64"]
            build_args += ["--build-arg=_JAVA_OPTIONS=-XX:UseSVE=0"]
        environment = {
            **os.environ,
            "IMAGE_NAME": self.profile.image_repository,
            "DEMO_VERSION": image_version,
            "IMAGE_VERSION": image_version,
        }
        return ["docker", "compose", *env_files, "build", *build_args, service], environment

    def _image_id(self, image: str) -> str:
        try:
            completed = subprocess.run(
                ["docker", "image", "inspect", "--format", "{{.Id}}", image],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=60,
                check=False,
            )
        except FileNotFoundError as exc:
            raise ImageBuildError("docker is not installed") from exc
        if completed.returncode or not completed.stdout.strip():
            raise ImageBuildError(f"built image {image} cannot be inspected")
        return completed.stdout.strip()


def _tail(value: str, lines: int = 20) -> str:
    return "\n".join(value.strip().splitlines()[-lines:])
