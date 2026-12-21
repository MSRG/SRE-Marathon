"""Director adapter for the second applications' update patches.

A patch (`faults.app_patches`) is applied to an export of the services monorepo at the application's
image pin. Its source hunks rebuild the one service it changes. Its manifest hunks are rendered
through the application's own deploy code, and only what they changed in that service's Deployment
and Service is carried onto the live objects. Both land in one in-place rollout (old pod first), the
strategy every treatment was measured under: a patch that leaves its new pod unready is then an
outage, not a rollout the old pod quietly outlives. `recover_patch` puts back the objects saved
before the first write.

A patch holds `<namespace>-<service>-deployment.lock`, the lock every other fault on that
Deployment takes (`faults.patch_actuator`), and keeps it until its objects are back.
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import io
import json
import logging
import os
import shutil
import subprocess
import tarfile
import tempfile
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

from faults import app_patches
from faults.app_inventory import inventory
from faults.app_patches import AppPatch
from faults.kube_conflict import retry_write
from faults.service_actuators import IMAGE_PULL_FAILURES, IN_PLACE_ROLLING_UPDATE, STATE_DIR
from harness import app_source, source_tree
from harness.errors import HarnessError
from harness.rollout import Rollout

logger = logging.getLogger("mirage.faults.app_patch_actuator")

REPO_ROOT = Path(__file__).resolve().parents[1]
MAVEN_IMAGE = "maven:3.9.9-eclipse-temurin-8"
"""The build every Train Ticket treatment was measured with: Maven 3.9.9 on Temurin JDK 8."""
MAVEN_CACHE = Path.home() / ".cache" / "sre-marathon" / "m2"
ROLL_TIMEOUT_S = 600.0
POLL_S = 5.0
RENDERED_KINDS = ("Service", "Deployment")
"""The objects a manifest hunk may change, in the order they are written."""


class AppPatchInjectionError(RuntimeError):
    """A second-application patch could not be built, rolled or put back."""


def run(argv: list[str], *, stdin: bytes | None = None, cwd: Path | None = None) -> bytes:
    """Every command this injector runs, so a test fakes one function."""
    result = subprocess.run(argv, input=stdin, cwd=cwd, capture_output=True, check=False)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).decode(errors="replace").strip()
        raise AppPatchInjectionError(f"{' '.join(argv[:3])} failed: {detail}")
    return result.stdout


def _services_repo() -> Path:
    return source_tree.services_source()


def _env_module(app: str, name: str) -> ModuleType:
    """An application's deploy code, loaded by path: `envs/<app>/` is not a package, and a bare
    `import deploy` would bind whichever application's module a test imported first."""
    path = REPO_ROOT / "envs" / "apps" / app / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"marathon_env_{app.replace('-', '_')}_{name}", path)
    if spec is None or spec.loader is None:
        raise AppPatchInjectionError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _named(items: list[Any]) -> bool:
    return all(isinstance(item, dict) and "name" in item for item in items)


def rebase(before: Any, after: Any, live: Any) -> Any:
    """``live`` carrying exactly what changed from ``before`` to ``after``, and nothing else.

    ``before`` and ``after`` are the pristine and patched renders of one object; ``live`` is that
    object as the cluster holds it, with the image pin, server defaults and anything the deploy
    added. Maps merge key by key, a list of named items merges by name (containers, env, volumes,
    mounts, named ports), and any other value the patch changed is taken whole from ``after``.
    """
    if before == after:
        return live
    if isinstance(before, dict) and isinstance(after, dict) and isinstance(live, dict):
        merged = dict(live)
        for key in before.keys() | after.keys():
            if key in before and key in after and before[key] == after[key]:
                # Untouched by the patch, so left as the cluster has it: the deploy may have dropped
                # it on purpose (Train Ticket's Services are ClusterIP, with no upstream nodePort).
                continue
            if key not in after:
                merged.pop(key, None)
            elif key not in live:
                merged[key] = copy.deepcopy(after[key])
            else:
                # A map or list the pristine render lacks merges into what the live object already
                # holds there: a volume the patch adds joins the pod's volumes, it does not replace them.
                empty = type(after[key])() if isinstance(after[key], (dict, list)) else None
                merged[key] = rebase(before.get(key, empty), after[key], live[key])
        return merged
    if isinstance(before, list) and isinstance(after, list) and isinstance(live, list):
        if _named(before) and _named(after) and _named(live):
            old = {item["name"]: item for item in before}
            new = {item["name"]: item for item in after}
            merged_items = []
            for item in live:
                name = item["name"]
                if name not in new:
                    if name not in old:
                        merged_items.append(item)
                elif name in old:
                    merged_items.append(rebase(old[name], new[name], item))
                else:
                    merged_items.append(copy.deepcopy(new[name]))
            present = {item["name"] for item in live}
            order = list(new)
            for position, name in enumerate(order):
                if name in present or old.get(name) == new[name]:
                    continue
                # After the item the patched render puts before it, so an added env var lands where
                # the patch wrote it.
                placed = [item["name"] for item in merged_items]
                earlier = [other for other in order[:position] if other in placed]
                index = placed.index(earlier[-1]) + 1 if earlier else 0
                merged_items.insert(index, copy.deepcopy(new[name]))
            return merged_items
    return copy.deepcopy(after)


def _clean(resource: dict[str, Any]) -> dict[str, Any]:
    clean = copy.deepcopy(resource)
    clean.pop("status", None)
    for field in ("creationTimestamp", "generation", "managedFields", "resourceVersion", "uid"):
        clean.get("metadata", {}).pop(field, None)
    return clean


def _serving_container(deployment: dict[str, Any], service: str) -> dict[str, Any]:
    containers = deployment["spec"]["template"]["spec"]["containers"]
    named = [container for container in containers if container.get("name") == service]
    if named or len(containers) == 1:
        return (named or containers)[0]
    raise AppPatchInjectionError(f"deployment {service!r} has no container named for it among {len(containers)}")


class AppPatchFaultInjector:
    """Roll one OB-UPD-* or TT-UPD-* patch into `namespace`, then put its objects back."""

    def __init__(self, namespace: str) -> None:
        self.namespace = namespace
        self.app = inventory(namespace)

    # --- the lock and the saved objects ---

    def _lock_path(self, patch: AppPatch) -> Path:
        return STATE_DIR / f"{self.namespace}-{patch.service}-deployment.lock"

    def _state_path(self, patch: AppPatch) -> Path:
        return STATE_DIR / f"{self.namespace}-{patch.service}-{patch.id.lower()}.json"

    def _acquire(self, patch: AppPatch) -> None:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        path = self._lock_path(patch)
        try:
            with path.open("x", encoding="utf-8") as lock:
                lock.write(f"patch:{patch.id}")
        except FileExistsError as error:
            holder = path.read_text(encoding="utf-8") if path.is_file() else "unknown"
            raise AppPatchInjectionError(
                f"deployment {self.namespace}/{patch.service} already has active fault {holder!r}"
            ) from error

    def _release(self, patch: AppPatch) -> None:
        path = self._lock_path(patch)
        if path.is_file() and path.read_text(encoding="utf-8") == f"patch:{patch.id}":
            path.unlink()

    # --- the cluster ---

    def _get(self, kind: str, name: str) -> dict[str, Any]:
        return json.loads(run(["kubectl", "get", kind.lower(), name, "-n", self.namespace, "-o", "json"]))

    def _replace(self, resource: dict[str, Any]) -> None:
        run(["kubectl", "replace", "-f", "-"], stdin=json.dumps(resource).encode())

    def _write(self, kind: str, service: str, build: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        def operation() -> None:
            current = self._get(kind, service)
            changed = build(_clean(current))
            changed["metadata"]["resourceVersion"] = current["metadata"]["resourceVersion"]
            self._replace(changed)

        retry_write(operation, describe=f"{self.namespace}/{kind.lower()}/{service}")

    def _await_rolled(self, service: str, image: str) -> None:
        """Return once the Deployment's old pods are gone and a rebuilt image has been pulled, or raise.

        Readiness is not the bar: a patch may leave the new pod unready on purpose. The bar is that
        no pod of the old template is left serving and, for a rebuilt image, that a pod of the new
        template holds it. A pod object exists before its image is pulled, and with the old pod
        already gone a pull that then fails would be an outage recorded as the patch's fault.
        """
        deadline = time.monotonic() + ROLL_TIMEOUT_S
        while True:
            deployment = self._get("Deployment", service)
            status, wanted = deployment.get("status", {}), deployment["spec"].get("replicas", 1)
            rolled = status.get("observedGeneration", 0) >= deployment["metadata"].get("generation", 0) and status.get(
                "updatedReplicas", 0
            ) == wanted == status.get("replicas", 0)
            if rolled and (not image or self._pulled(deployment, image)):
                return
            if time.monotonic() >= deadline:
                raise AppPatchInjectionError(f"{self.namespace}/{service} did not roll within {ROLL_TIMEOUT_S:.0f}s")
            time.sleep(POLL_S)

    def _pulled(self, deployment: dict[str, Any], image: str) -> bool:
        """Whether a pod running ``image`` has it on its node; raises once its pull has failed.

        The pod's spec names the image as written, while its status may carry the normalised
        reference, so the container is matched by name through the spec.
        """
        labels = ",".join(f"{k}={v}" for k, v in deployment["spec"]["selector"]["matchLabels"].items())
        pods = json.loads(run(["kubectl", "get", "pods", "-n", self.namespace, "-l", labels, "-o", "json"]))
        for pod in pods["items"]:
            names = {c["name"] for c in pod.get("spec", {}).get("containers", []) if c.get("image") == image}
            for container in pod.get("status", {}).get("containerStatuses", []):
                if container.get("name") not in names:
                    continue
                reason = container.get("state", {}).get("waiting", {}).get("reason")
                if reason in IMAGE_PULL_FAILURES:
                    raise AppPatchInjectionError(f"{image} cannot be pulled: {reason}")
                if container.get("imageID"):
                    return True
        return False

    # --- the build ---

    def _pin(self) -> dict[str, Any]:
        return json.loads(self.app.image_pin.read_text(encoding="utf-8"))

    def _export(self, patch: AppPatch, into: Path, *, patched: bool) -> Path:
        into.mkdir(parents=True)
        pinned = self._pin()["source_commit"]
        tree = source_tree.resolve(_services_repo())
        if tree.is_git:
            archive = run(["git", "-C", str(tree.path), "archive", pinned, patch.source_subdir])
            with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
                tar.extractall(into, filter="data")
        else:
            # An export is one commit's files; it must be the commit the images were pinned at.
            if tree.commit != pinned:
                raise AppPatchInjectionError(
                    f"{tree.path} is an export of {tree.commit[:12]}, not of the pinned {pinned[:12]}"
                )
            shutil.copytree(tree.path / patch.source_subdir, into / patch.source_subdir, symlinks=True)
        if patched:
            run(["git", "apply", "--check", str(patch.patch_file)], cwd=into)
            run(["git", "apply", str(patch.patch_file)], cwd=into)
        return into

    def image_name(self, patch: AppPatch) -> str:
        pin = self._pin()
        digest = hashlib.sha256(patch.patch_file.read_bytes()).hexdigest()
        tag = f"{patch.id.lower()}-{pin['source_commit'][:12]}-{digest[:12]}"
        if "image_repository" in pin:
            repository = pin["image_repository"]
        else:
            repository = "/".join(
                part for part in (pin.get("image_registry", "").rstrip("/"), "mirage/train-ticket") if part
            )
        return f"{repository}/{patch.service}:{tag}"

    def _build(self, patch: AppPatch, tree: Path, image: str) -> None:
        source = tree / patch.source_subdir
        if patch.app == "online-boutique":
            # The same context the agent's own fix-forward builds from: `cartservice` keeps
            # its Dockerfile a level down, where `src/<service>` has none.
            context = app_source.for_namespace(self.namespace).build_context(patch.service)
            run(["docker", "build", "--tag", image, str(source / context)])
            return
        reference, digest = self._tt_runtime(patch)
        artifact = patch.treatment["image_path"]
        copied = json.dumps([f"target/{Path(artifact).name}", artifact])
        dockerfile = f"FROM {reference}@{digest}\nCOPY {copied}\n"

        MAVEN_CACHE.mkdir(parents=True, exist_ok=True)
        run(
            [
                "docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}",
                "--volume", f"{source}:/build", "--volume", f"{MAVEN_CACHE}:/m2", "--workdir", "/build",
                MAVEN_IMAGE,
                "mvn", "--batch-mode", "--quiet", "-Duser.home=/m2", "-Dmaven.repo.local=/m2/repository",
                "--projects", patch.service, "--also-make", "-DskipTests", "package",
            ]
        )  # fmt: skip
        run(
            ["docker", "build", "--tag", image, "--file", "-", str(source / patch.service)],
            stdin=dockerfile.encode(),
        )

    def _tt_runtime(self, patch: AppPatch) -> tuple[str, str]:
        """Use the pinned service runtime so Java and its launch options match the baseline."""
        matches = [
            (repository, image["digest"])
            for reference, image in self._pin()["images"].items()
            if (repository := reference.rsplit(":", 1)[0]).endswith(f"/{patch.service}")
        ]
        if len(matches) != 1:
            raise AppPatchInjectionError(f"{patch.id}: expected one pinned image for {patch.service}")
        return matches[0]

    def _image_file(self, image: str, path: str) -> bytes:
        container = run(["docker", "create", image]).decode().strip()
        try:
            archive = run(["docker", "cp", f"{container}:{path}", "-"])
        finally:
            run(["docker", "rm", container])
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            member = tar.next()
            extracted = tar.extractfile(member) if member else None
            if extracted is None:
                raise AppPatchInjectionError(f"{image} has no file at {path}")
            return extracted.read()

    def verify(self, patch: AppPatch, image: str) -> None:
        """Refuse an image the patch did not reach, against the author's measured treatment.

        A build that silently dropped the patch would otherwise inject the pin under a patch's name.
        Online Boutique records the hash of each file the patch changes inside the image, the
        generated gRPC bindings included, and every one is checked. A Train Ticket jar is
        not byte-reproducible, so its record names what is: the `application.yml` entry, and whether
        the gateway filter class the code patches add is present.
        """
        record = patch.treatment
        if "application_yaml_sha256" not in record:
            directory = record["image_path"].rsplit("/", 1)[0]
            expected = {record["image_path"]: record["image_content_sha256"]}
            for name, binding in record.get("generated_bindings", {}).items():
                expected[f"{directory}/{name}"] = binding["image_content_sha256"]
            context = f"{patch.source_subdir}/src/{patch.service}/"
            changed = {
                f"{directory}/{path.removeprefix(context)}" for path in patch.source_files if path.startswith(context)
            }
            if not changed <= expected.keys():
                raise AppPatchInjectionError(f"{patch.id}: no measured hash for {sorted(changed - expected.keys())}")
            for path, digest in expected.items():
                if hashlib.sha256(self._image_file(image, path)).hexdigest() != digest:
                    raise AppPatchInjectionError(f"{image}: {path} is not the measured treatment")
            return
        content = self._image_file(image, record["image_path"])
        with zipfile.ZipFile(io.BytesIO(content)) as jar:
            names = jar.namelist()
            configs = [name for name in names if name.endswith("classes/application.yml") or name == "application.yml"]
            if (
                len(configs) != 1
                or hashlib.sha256(jar.read(configs[0])).hexdigest() != record["application_yaml_sha256"]
            ):
                raise AppPatchInjectionError(f"{image}: application.yml is not the measured treatment's")
            if "filter_class_present" in record:
                present = any(name.endswith("gateway/RequestCompatibilityFilter.class") for name in names)
                if present != record["filter_class_present"]:
                    raise AppPatchInjectionError(f"{image}: the gateway filter class is not as measured")

    def build(self, patch: AppPatch) -> str:
        """The patch's image, built once and verified every time; a pre-built image is reused."""
        image = self.image_name(patch)
        try:
            run(["docker", "image", "inspect", image])
        except AppPatchInjectionError:
            with tempfile.TemporaryDirectory(prefix=f"{patch.id.lower()}-") as scratch:
                self._build(patch, self._export(patch, Path(scratch) / "patched", patched=True), image)
        self.verify(patch, image)
        return image

    def render_changes(self, patch: AppPatch) -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
        """What the patch's manifest hunks change, as ``{kind: (pristine render, patched render)}``."""
        with tempfile.TemporaryDirectory(prefix=f"{patch.id.lower()}-") as scratch:
            before = self._render(self._export(patch, Path(scratch) / "pristine", patched=False))
            after = self._render(self._export(patch, Path(scratch) / "patched", patched=True))
        changed = sorted(key for key in before.keys() | after.keys() if before.get(key) != after.get(key))
        wanted = [(kind, patch.service) for kind in RENDERED_KINDS]
        if not changed or any(key not in wanted or key not in before or key not in after for key in changed):
            raise AppPatchInjectionError(
                f"{patch.id}: its manifest hunks must change only {patch.service}'s Deployment or Service, "
                f"and they change {changed}"
            )
        return {kind: (before[(kind, name)], after[(kind, name)]) for kind, name in changed}

    def _render(self, tree: Path) -> dict[tuple[str, str], dict[str, Any]]:
        """The application's manifests as ``tree`` holds them, one entry per object.

        Online Boutique's are Helm templates, so they are rendered the way `deploy.py` installs
        them. Train Ticket's upstream YAML is read as written. Its deploy transform rebuilds every
        container's env and refuses a pod with a volume, which would drop two of the six Train
        Ticket manifest patches. The change the author measured is the one in the upstream file.
        """
        if self.app.app == "online-boutique":
            deploy = _env_module("online-boutique", "deploy")
            release = json.loads(deploy.METADATA.read_text())["Helm Config"]["release_name"]
            chart = tree / "online-boutique" / "helm-chart"
            resources = deploy.helm_template(chart, release, self.namespace, self._pin(), self.app.zone)
        else:
            upstream = _env_module("train-ticket", "manifests").load_upstream(tree)
            resources = [*upstream.deployments, *upstream.services]
        return {(doc["kind"], doc["metadata"]["name"]): doc for doc in resources}

    # --- the Director's two calls ---

    def inject_patch(self, patch_id: str) -> dict[str, object]:
        patch = app_patches.load(patch_id)
        if patch.app != self.app.app:
            raise AppPatchInjectionError(f"{patch_id} is a {patch.app} patch; {self.namespace} runs {self.app.app}")
        self._acquire(patch)
        state = self._state_path(patch)
        try:
            image = self.build(patch) if patch.rebuilds else ""
            if image:
                Rollout(repository=image.rsplit("/", 1)[0], run=lambda argv: run(argv).decode()).publish([image])
            changes = self.render_changes(patch) if patch.reconfigures else {}
            kinds = [kind for kind in RENDERED_KINDS if kind in changes or kind == "Deployment"]
            state.write_text(json.dumps({kind: self._get(kind, patch.service) for kind in kinds}), encoding="utf-8")
            for kind in kinds:
                self._write(kind, patch.service, self._changer(patch, kind, changes.get(kind), image))
            self._await_rolled(patch.service, image)
        except (HarnessError, RuntimeError, KeyError, ValueError, OSError) as error:
            try:
                if state.is_file():
                    self._restore(patch)
            except (RuntimeError, KeyError, ValueError, OSError) as rollback_error:
                raise AppPatchInjectionError(
                    f"{patch_id} apply failed: {error}; rollback failed: {rollback_error}"
                ) from error
            self._release(patch)
            raise AppPatchInjectionError(f"{patch_id} apply failed and was rolled back: {error}") from error
        logger.info("rolled %s into %s/%s (%s)", patch_id, self.namespace, patch.service, image or "manifests only")
        return {"image": image, "changed": kinds}

    def _changer(
        self, patch: AppPatch, kind: str, change: tuple[dict, dict] | None, image: str
    ) -> Callable[[dict[str, Any]], dict[str, Any]]:
        def build(live: dict[str, Any]) -> dict[str, Any]:
            changed = rebase(*change, live) if change else live
            if kind == "Deployment":
                if image:
                    _serving_container(changed, patch.service)["image"] = image
                changed["spec"]["strategy"] = copy.deepcopy(IN_PLACE_ROLLING_UPDATE)
            return changed

        return build

    def _restore(self, patch: AppPatch) -> None:
        saved = json.loads(self._state_path(patch).read_text(encoding="utf-8"))
        for kind in RENDERED_KINDS:
            if kind in saved:
                self._write(kind, patch.service, lambda _live, original=saved[kind]: _clean(original))
        run(
            [
                "kubectl", "rollout", "status", f"deployment/{patch.service}", "-n", self.namespace,
                f"--timeout={ROLL_TIMEOUT_S:.0f}s",
            ]
        )  # fmt: skip
        self._state_path(patch).unlink()

    def recover_patch(self, patch_id: str) -> dict[str, object]:
        """Put the saved objects back; the lock stays until they are, so a failed revert is retried."""
        patch = app_patches.load(patch_id)
        if self._state_path(patch).is_file():
            self._restore(patch)
        self._release(patch)
        logger.info("reverted %s in %s/%s", patch_id, self.namespace, patch.service)
        return {"restored": patch.service}
