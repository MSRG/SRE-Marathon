"""Publish service images and wait for Kubernetes rollouts to serve them."""

from __future__ import annotations

import json
import logging
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from harness.errors import HarnessError

logger = logging.getLogger("marathon.harness.rollout")

KIND_CLUSTER = "mirage"
"""The kind cluster `envs/apps/astronomy-shop/build_images.py` and `scripts/env/up.sh` both name."""

READY_TIMEOUT_S = 600.0
"""How long a rolled service is given to serve its new image before the roll is called failed."""

POLL_INTERVAL_S = 5.0

COMMAND_TIMEOUT_S = 900.0
"""A `kind load` copies every layer to every worker, which is minutes on a cold image."""

CommandRunner = Callable[[Sequence[str]], str]
"""One command, run to completion, returning its stdout."""


class RolloutError(HarnessError):
    """An image could not be published, rolled, or seen to serve."""


def run_command(argv: Sequence[str]) -> str:
    """Run one command the caller built."""
    try:
        completed = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=COMMAND_TIMEOUT_S,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RolloutError(f"{argv[0]} is not installed") from exc
    except subprocess.TimeoutExpired as exc:
        raise RolloutError(f"{' '.join(argv)} exceeded {COMMAND_TIMEOUT_S:g} seconds") from exc
    if completed.returncode:
        detail = completed.stderr.strip() or completed.stdout.strip()
        raise RolloutError(f"{' '.join(argv)} failed: {detail or f'exit {completed.returncode}'}")
    return completed.stdout.strip()


KIND_CONTEXT_PREFIX = "kind-"
"""Every context `kind` writes is named ``kind-<cluster>``; it is the one fact that identifies one."""


def targets_kind(run: CommandRunner = run_command) -> bool | None:
    """Whether the cluster kubectl currently targets is a kind cluster, or None when it cannot say."""
    try:
        context = run(["kubectl", "config", "current-context"]).strip()
    except RolloutError as exc:
        logger.warning("no kubectl context could be read (%s); the image name decides the publish route", exc)
        return None
    return context.startswith(KIND_CONTEXT_PREFIX) if context else None


def publishes_to_registry(repository: str, *, run: CommandRunner = run_command) -> bool:
    """Whether freshly built images are pushed to a registry rather than loaded into kind."""
    kind = targets_kind(run)
    if kind is not None:
        return not kind
    first = repository.split("/")[0]
    return "." in first or ":" in first


@dataclass(frozen=True)
class Rollout:
    """How this cluster receives images, and how patiently a roll is waited on."""

    repository: str
    cluster: str = KIND_CLUSTER
    ready_timeout_s: float = READY_TIMEOUT_S
    poll_interval_s: float = POLL_INTERVAL_S
    run: CommandRunner = field(default=run_command)

    def publish(self, images: Sequence[str]) -> str:
        """Put freshly built images where this cluster's nodes will find them."""
        if not images:
            raise RolloutError("nothing to publish")
        if publishes_to_registry(self.repository, run=self.run):
            for image in images:
                logger.info("pushing %s", image)
                self.run(["docker", "push", image])
            return "push"
        nodes = self._worker_nodes()
        command = ["kind", "load", "docker-image", "--name", self.cluster]
        if nodes:
            command += ["--nodes", ",".join(nodes)]
        logger.info("kind load %s onto %s", list(images), nodes or "all nodes")
        self.run([*command, *images])
        return "load"

    def roll(self, service: str, image: str, namespace: str, container: str | None = None) -> str:
        """Point one Deployment's serving container at ``image``."""
        return self.run(
            [
                "kubectl",
                "set",
                "image",
                f"deployment/{service}",
                f"{container or service}={image}",
                "--namespace",
                namespace,
            ]
        )

    def wait_service_on_image(self, service: str, image: str, namespace: str, container: str | None = None) -> dict:
        """Block until Ready pods for ``service`` actually run ``image``, or raise."""
        deadline = time.monotonic() + self.ready_timeout_s
        status: dict = {}
        while True:
            payload = json.loads(self.run(["kubectl", "get", "pods", "--namespace", namespace, "--output", "json"]))
            status = service_rollout_status(payload.get("items") or [], service, image, container)
            if status["done"]:
                logger.info("%s/%s is serving %s", namespace, service, image)
                return status
            if status["pulling_target"]:
                raise RolloutError(
                    f"{namespace}/{service} cannot pull {image} after publish: {status['pulling_target']}"
                )
            if time.monotonic() >= deadline:
                raise RolloutError(
                    f"{namespace}/{service} never reached {image} within {self.ready_timeout_s:.0f}s: {status}"
                )
            time.sleep(self.poll_interval_s)

    def _worker_nodes(self) -> list[str]:
        """The nodes that can run application pods."""
        payload = json.loads(self.run(["kubectl", "get", "nodes", "--output", "json"]))
        return sorted(
            node.get("metadata", {}).get("name", "")
            for node in payload.get("items") or []
            if "node-role.kubernetes.io/control-plane" not in (node.get("metadata", {}).get("labels") or {})
        )


def service_rollout_status(pods: list[dict], service: str, image: str, container: str | None = None) -> dict:
    """Whether the Ready pods of ``service`` are on ``image``, and what they are on if not."""
    serving: list[dict] = []
    pulling: list[dict] = []
    for pod in pods:
        metadata = pod.get("metadata") or {}
        name = metadata.get("name", "")
        label = (metadata.get("labels") or {}).get("opentelemetry.io/name")
        if (label if label is not None else name.rsplit("-", 2)[0]) != service:
            continue
        containers = pod.get("spec", {}).get("containers") or []
        serving_name = container or service
        served = next(
            (one for one in containers if one.get("name") == serving_name), containers[0] if containers else {}
        )
        row = {"pod": name, "image": served.get("image", ""), **_container_state(pod, served.get("name"))}
        if row["waiting"] in ("ImagePullBackOff", "ErrImagePull"):
            pulling.append(row)
        if row["ready"]:
            serving.append(row)
    on_target = [row for row in serving if row["image"] == image]
    stale = [row for row in serving if row["image"] != image]
    return {
        "serving": serving,
        "stale": stale,
        "on_target": on_target,
        "pulling_target": [row for row in pulling if row["image"] == image],
        "done": bool(on_target) and not stale,
    }


def _container_state(pod: dict, container_name: str | None) -> dict:
    for status in pod.get("status", {}).get("containerStatuses") or []:
        if status.get("name") == container_name:
            return {
                "ready": bool(status.get("ready")),
                "waiting": ((status.get("state") or {}).get("waiting") or {}).get("reason") or "",
            }
    return {"ready": False, "waiting": ""}
