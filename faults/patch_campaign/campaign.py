"""Run update patches through the cluster one at a time, on a configurable interval.

One step per patch: apply it to a detached worktree of the source ref, build the services it
touches, verify the patch actually reached each image, load into kind, roll the Deployments, wait
for every pod to become Ready, then hold for the interval before moving on. Every run — whether
driven by a Director schedule or invoked directly via this CLI — writes its own timestamped
`runs/director/patch-campaign-<utc>.jsonl` in Director's own row schema (`kind: "injection"`,
`fault_key: "patch.<ID>"`). Each invocation keeps its own journal for inspection.

Two deliberate departures from `faults/change_induced/tools/build_update_image.sh`:

* **Builds use the layer cache.** That script forces `--no-cache` because a cached build once
  silently dropped a patch. The anchor assertion it added is what actually catches that, and it is
  kept here in full; `--no-cache` on every service of every patch turns a campaign into hours. Pass
  `--no-cache` to restore the strict path.
* **Injection rolls the Deployment** rather than adding a bare Pod beside it. The Deployment form
  makes the fault a real revision, so `kubectl rollout undo` and image-digest durability checks work
  the way they do for any deploy. The bare-Pod form the problems corpus was measured with leaves the
  healthy replica serving and is the better shape for slice-scoped exposure; it is not implemented
  here, and a card that needs partial exposure should say so.
"""

import hashlib
import json
import logging
import os
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from harness import source_tree
from harness.rollout import publishes_to_registry

from .catalog import Patch
from .errors import BuildError, CampaignRunningError

logger = logging.getLogger("mirage.faults.patch_campaign")

REPO_ROOT = Path(__file__).resolve().parents[2]
IMAGE_PIN = REPO_ROOT / "envs" / "apps" / "astronomy-shop" / "image-pin.json"
DIRECTOR_DIR = REPO_ROOT / "runs" / "director"
WORKTREE = Path("/tmp/mirage-campaign-src")
LOCK = Path("/tmp/mirage-campaign.lock")


def _pinned_repository() -> str:
    """The image repository `build_images.py` last published, read from the pin it writes.

    Hardcoding `mirage/demo` was safe only while every cluster was kind, where an image on this
    Docker host *is* an image on the node. `build_images.py --registry HOST` writes a
    host-qualified repository into the pin instead, and the nodes of a cluster of real machines pull
    from that host. Reading the pin is what keeps the two halves of the image story — the baseline
    build and the patched rebuild — naming the same thing.
    """
    try:
        return str(json.loads(IMAGE_PIN.read_text())["image_repository"])
    except (OSError, KeyError, json.JSONDecodeError):
        return "mirage/demo"


IMAGE_REPOSITORY = _pinned_repository()
"""Where patched images are named, following the pin rather than assuming kind."""

CLUSTER = "mirage"
# The Astronomy Shop runs as per-site active and DR stacks, not one namespace. A patch
# targets one site's *active* stack: that keeps the fault slice-scoped to one site, which is the
# exposure shape the taxonomy calls slice-scoped tier-2, and leaves the peer site as a control.
DEFAULT_NAMESPACE = "astronomy-shop-a"


def kubectl(namespace: str, *args: str) -> str:
    result = subprocess.run(["kubectl", "--namespace", namespace, *args], capture_output=True, text=True)
    if result.returncode:
        raise BuildError(f"kubectl {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


@dataclass(frozen=True)
class CampaignConfig:
    """How the campaign paces itself and where it builds from."""

    fork: Path
    source_ref: str = "HEAD"  # the CLI passes the image pin's source_commit; callers name a ref explicitly
    interval_seconds: float = 60.0
    ready_timeout_seconds: float = 600.0
    namespace: str = DEFAULT_NAMESPACE
    no_cache: bool = False
    accumulate: bool = False
    dry_run: bool = False
    build_only: bool = False
    provenance_tags: bool = True


@dataclass
class StepResult:
    patch_id: str
    services: tuple[str, ...]
    status: str
    detail: str = ""
    images: dict[str, str] = field(default_factory=dict)


def default_fork() -> Path:
    return source_tree.astronomy_source()


def baseline_tag() -> str:
    if not IMAGE_PIN.is_file():
        raise BuildError(f"{IMAGE_PIN} not found — build the baseline first (make app-images)")
    return json.loads(IMAGE_PIN.read_text())["image_tag"]


def baseline_source_commit() -> str:
    """Return the exact application source commit named by the deployable image pin."""
    if not IMAGE_PIN.is_file():
        raise BuildError(f"{IMAGE_PIN} not found — build the baseline first (make app-images)")
    value = str(json.loads(IMAGE_PIN.read_text()).get("source_commit") or "")
    if not value:
        raise BuildError(f"{IMAGE_PIN} has no source_commit")
    return value


def _resolve_source_ref(fork: Path, source_ref: str) -> str:
    """Accept a local branch, or the same name on origin (common when the fork was only cloned)."""
    for candidate in (source_ref, f"origin/{source_ref}"):
        result = subprocess.run(
            ["git", "-C", str(fork), "rev-parse", "--verify", candidate],
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            return candidate
    raise BuildError(f"source ref {source_ref!r} not in {fork} (no local branch and no origin/{source_ref})")


def _source_repository(config: CampaignConfig) -> tuple[Path, str]:
    """The repository the worktree is taken from, and the ref to take inside it.

    A checkout is its own repository and any of its refs may be asked for. An export has one
    commit and no history: its repository holds exactly that commit at HEAD, so the pin's commit —
    the ref the CLI asks for by default — is that HEAD, and any other ref is refused downstream.
    """
    tree = source_tree.resolve(config.fork)
    repo = source_tree.repository(tree)
    ref = config.source_ref
    if not tree.is_git and ref in (tree.commit, tree.short, "HEAD"):
        ref = "HEAD"
    return repo, ref


def worktree_commit() -> str:
    """The source commit the worktree stands at, as the export names it or as git records it."""
    return source_tree.resolve(WORKTREE).commit


def prepare_worktree(config: CampaignConfig) -> Path:
    """A detached worktree of the source ref: the operator's checkout is never moved."""
    repo, ref = _source_repository(config)
    if WORKTREE.exists():
        subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(WORKTREE)], check=False)
        shutil.rmtree(WORKTREE, ignore_errors=True)
    # /tmp may be cleared independently of the persistent source-view repository.
    # Remove its dangling registrations even when the worktree directory is gone.
    subprocess.run(["git", "-C", str(repo), "worktree", "prune", "--expire=now"], check=True)
    source_ref = _resolve_source_ref(repo, ref)
    result = subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "--detach", str(WORKTREE), source_ref],
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise BuildError(f"worktree add {source_ref} failed: {result.stderr.strip() or result.stdout.strip()}")
    return WORKTREE


def reset_worktree() -> None:
    subprocess.run(["git", "-C", str(WORKTREE), "checkout", "--", "."], check=True)
    subprocess.run(["git", "-C", str(WORKTREE), "clean", "-fdq"], check=True)


def patch_applies(patch: Patch) -> bool:
    result = subprocess.run(
        ["git", "-C", str(WORKTREE), "apply", "--check", str(patch.patch_file)], capture_output=True
    )
    return result.returncode == 0


def apply_patch(patch: Patch) -> None:
    result = subprocess.run(
        ["git", "-C", str(WORKTREE), "apply", str(patch.patch_file)], capture_output=True, text=True
    )
    if result.returncode:
        raise BuildError(f"{patch.id}: patch did not apply — {result.stderr.strip().splitlines()[:1]}")


def image_version(patch: Patch, config: CampaignConfig) -> str:
    """Bind a patch image tag to both the source pin and the exact patch bytes."""
    if not config.provenance_tags:
        return patch.id.lower()
    source = worktree_commit()
    patch_sha = hashlib.sha256(patch.patch_file.read_bytes()).hexdigest()
    return f"{patch.id.lower()}-{source[:12]}-{patch_sha[:12]}"


def image_name(patch: Patch, service: str, config: CampaignConfig) -> str:
    return f"{IMAGE_REPOSITORY}:{image_version(patch, config)}-{service}"


def image_exists(tag: str) -> bool:
    return subprocess.run(["docker", "image", "inspect", tag], capture_output=True).returncode == 0


def compose_build_options(source: Path = WORKTREE) -> tuple[list[str], list[str]]:
    """Mirror the fork's ARM-only Java workaround without poisoning x86 builds."""
    env_files = [arg for name in (".env", ".env.override") for arg in ("--env-file", name)]
    build_args: list[str] = []
    if (source / ".env.arm64").is_file() and os.uname().machine == "arm64":
        env_files += ["--env-file", ".env.arm64"]
        build_args += ["--build-arg=_JAVA_OPTIONS=-XX:UseSVE=0"]
    return env_files, build_args


def build_service(patch: Patch, service: str, config: CampaignConfig) -> str:
    tag = image_name(patch, service, config)
    # An image already built for this patch is reused, but only after the same anchor assertion a
    # fresh build gets. The rebuild is not what makes an image trustworthy — the assertion is — and
    # re-running it costs a full recompile per service whenever the layer cache has been reclaimed,
    # which is what turns a timed campaign into an hour of compiling.
    if not config.no_cache and image_exists(tag):
        verify_anchor(patch, service, tag)
        return tag
    env_files, build_args = compose_build_options()
    command = ["docker", "compose", *env_files, "build"]
    if config.no_cache:
        command.append("--no-cache")
    command += [*build_args, service]
    version = image_version(patch, config)

    result = subprocess.run(
        command,
        cwd=WORKTREE,
        env={
            **os.environ,
            "IMAGE_NAME": IMAGE_REPOSITORY,
            "DEMO_VERSION": version,
            "IMAGE_VERSION": version,
        },
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise BuildError(f"{patch.id}/{service}: build failed — {result.stderr.strip().splitlines()[-1:]}")
    verify_anchor(patch, service, tag)
    return tag


def file_contains_anchor(path: Path, anchor: str, *, chunk_size: int = 1024 * 1024) -> bool:
    """Find source strings in native images without assuming their binary encoding.

    Go, JavaScript, and Python service artifacts retain UTF-8/ASCII strings. The cart service is
    published as a .NET NativeAOT executable, whose managed strings are UTF-16LE. Scan for both
    representations and retain enough overlap to catch a match split across read chunks.
    """
    needles = (anchor.encode("utf-8"), anchor.encode("utf-16le"))
    overlap_size = max(len(needle) for needle in needles) - 1
    overlap = b""
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            window = overlap + chunk
            if any(needle in window for needle in needles):
                return True
            overlap = window[-overlap_size:]
    return False


def verify_anchor(patch: Patch, service: str, tag: str) -> None:
    """Assert the patch actually reached the image.

    Exports the filesystem and greps it rather than running a shell in the container: these runtime
    images are distroless, so `docker run sh` fails identically whether or not the patch landed.
    """
    anchor = patch.anchor(service)
    if not anchor:
        return
    container = subprocess.check_output(["docker", "create", tag], text=True).strip()
    tarball = Path(f"/tmp/mirage-campaign-{patch.id}-{service}.tar")
    try:
        with tarball.open("wb") as handle:
            subprocess.run(["docker", "export", container], stdout=handle, check=True)
        if not file_contains_anchor(tarball, anchor):
            raise BuildError(f"{patch.id}/{service}: anchor {anchor!r} absent — the patch did not reach the image")
    finally:
        subprocess.run(["docker", "rm", "-f", container], capture_output=True)
        tarball.unlink(missing_ok=True)


def schedule_nodes(current_pod_nodes: set[str], node_items: list[dict]) -> list[str]:
    """Every worker that can receive a replacement pod.

    Current pod placement is not a scheduling constraint. The site namespaces do not pin their
    Deployments to one zone, so a replacement for a pod on a z-a worker can legitimately land on
    z-b. Loading only the current zones caused that replacement to enter ImagePullBackOff. Keep the
    argument because callers already collect it, but never use it to narrow the eligible workers.
    """
    del current_pod_nodes
    workers: list[str] = []
    for node in node_items:
        name = node.get("metadata", {}).get("name", "")
        labels = node.get("metadata", {}).get("labels") or {}
        if "node-role.kubernetes.io/control-plane" in labels:
            continue
        workers.append(name)
    return sorted(workers)


def configured_publish_nodes(
    current: set[str], node_items: list[dict], workload_specs: list[dict], requested: list[str]
) -> list[str]:
    """Allow a smaller publication set only when it covers every possible worker.

    An explicit nodeSelector is required on every workload. Required affinity may
    further narrow placement; ignoring it here is conservative. Current placement
    alone never justifies omitting a replacement node.
    """
    workers = schedule_nodes(current, node_items)
    chosen = set(requested)
    if not chosen or not chosen <= set(workers):
        raise BuildError("configured publication nodes include an unknown or non-worker node")
    if not workload_specs or any(not spec.get("nodeSelector") for spec in workload_specs):
        raise BuildError("bounded publication requires explicit nodeSelectors on every workload")
    eligible = {
        node["metadata"]["name"]
        for node in node_items
        if node["metadata"]["name"] in workers
        and any(
            all(
                node.get("metadata", {}).get("labels", {}).get(key) == value
                for key, value in spec["nodeSelector"].items()
            )
            for spec in workload_specs
        )
    }
    if not eligible or not (eligible | current) <= chosen:
        raise BuildError("configured publication nodes omit a worker that can receive a replacement")
    return sorted(chosen)


def target_nodes(namespace: str) -> list[str]:
    payload = json.loads(kubectl(namespace, "get", "pods", "--output", "json"))
    current = {item["spec"]["nodeName"] for item in payload["items"] if item["spec"].get("nodeName")}
    result = subprocess.run(["kubectl", "get", "nodes", "--output", "json"], capture_output=True, text=True)
    if result.returncode:
        raise BuildError(f"kubectl get nodes failed: {result.stderr.strip()}")
    nodes = json.loads(result.stdout).get("items") or []
    configured = os.environ.get("MIRAGE_PATCH_KIND_NODES", "")
    if configured:
        deployments = json.loads(kubectl(namespace, "get", "deploy", "--output", "json"))["items"]
        specs = [deployment["spec"]["template"]["spec"] for deployment in deployments]
        return configured_publish_nodes(
            current, nodes, specs, [name.strip() for name in configured.split(",") if name.strip()]
        )
    return schedule_nodes(current, nodes)


def publish(images: list[str], namespace: str) -> None:
    """Put freshly built images where this cluster's nodes will find them.

    Two ways, the same two `envs/apps/astronomy-shop/build_images.py` already chooses between, and for the same
    reason. A kind node cannot reach this host's Docker daemon, so images are copied in. A node that
    is a real machine can reach a registry but not this host, so images are pushed instead — and
    `kind` is not even installed there, which is how this path first failed: `FileNotFoundError:
    'kind'`, at the first patch fault of an otherwise healthy run.

    The target cluster decides (`harness.rollout.publishes_to_registry`): a kind context loads,
    anything else pushes, and only a host with no readable context falls back to the pin's name.
    """
    if publishes_to_registry(IMAGE_REPOSITORY):
        logger.info("pushing %s to %s", images, IMAGE_REPOSITORY.split("/")[0])
        for image in images:
            result = subprocess.run(["docker", "push", image], capture_output=True, text=True)
            if result.returncode:
                raise BuildError(f"docker push {image} failed: {result.stderr.strip() or result.stdout.strip()}")
        return
    load_into_kind(images, namespace)


def load_into_kind(images: list[str], namespace: str) -> None:
    nodes = target_nodes(namespace)
    command = ["kind", "load", "docker-image", "--name", CLUSTER]
    if nodes:
        command += ["--nodes", ",".join(nodes)]
    logger.info("kind load %s onto %s", images, nodes or "all nodes")
    result = subprocess.run([*command, *images], capture_output=True, text=True)
    if result.returncode:
        raise BuildError(f"kind load failed: {result.stderr.strip() or result.stdout.strip()}")


def roll(patch: Patch, service: str, image: str, namespace: str) -> None:
    kubectl(namespace, "set", "image", f"deployment/{service}", f"{service}={image}")
    for name, value in patch.env(service).items():
        kubectl(namespace, "set", "env", f"deployment/{service}", f"{name}={value}")


def service_rollout_status(pod_items: list[dict], service: str, want_image: str) -> dict[str, object]:
    """Whether Ready pods for `service` are actually on `want_image`.

    Replica-count Ready is not enough: a rolling revert keeps the old Ready pod until the new
    one pulls, so ImagePullBackOff looks like a healthy Deployment.
    """
    serving: list[dict[str, object]] = []
    pulling: list[dict[str, object]] = []
    for pod in pod_items:
        name = pod.get("metadata", {}).get("name", "")
        labels = pod.get("metadata", {}).get("labels", {})
        # The label is authoritative when present. The name-prefix fallback exists for pods that
        # lack it, but on its own it matches any service whose name extends this one — waiting for
        # `frontend` counted `frontend-proxy` as a stale frontend pod, so the wait could never
        # finish and every revert of such a service hung until timeout.
        label = labels.get("opentelemetry.io/name")
        if label is not None:
            if label != service:
                continue
        elif not name.startswith(f"{service}-"):
            continue
        containers = pod.get("spec", {}).get("containers") or []
        image = next((c.get("image") for c in containers if c.get("name") == service), "")
        if not image and containers:
            image = containers[0].get("image", "")
        ready = False
        wait_reason = ""
        for status in pod.get("status", {}).get("containerStatuses") or []:
            if status.get("name") not in {service, containers[0].get("name") if containers else ""}:
                continue
            ready = bool(status.get("ready"))
            wait_reason = ((status.get("state") or {}).get("waiting") or {}).get("reason") or ""
            break
        row = {"pod": name, "image": image, "ready": ready, "wait": wait_reason}
        if wait_reason in {"ImagePullBackOff", "ErrImagePull"}:
            pulling.append(row)
        if ready:
            serving.append(row)
    stale = [row for row in serving if row["image"] != want_image]
    on_target = [row for row in serving if row["image"] == want_image]
    pulling_target = [row for row in pulling if row["image"] == want_image]
    return {
        "serving": serving,
        "stale": stale,
        "on_target": on_target,
        "pulling": pulling,
        "done": bool(on_target) and not stale and not pulling_target,
    }


def wait_service_on_image(service: str, want_image: str, namespace: str, timeout: float) -> None:
    """Block until Ready pods for `service` run `want_image`, or raise."""
    deadline = time.monotonic() + timeout
    last: dict[str, object] = {}
    while time.monotonic() < deadline:
        payload = json.loads(kubectl(namespace, "get", "pods", "--output", "json"))
        last = service_rollout_status(payload.get("items") or [], service, want_image)
        if last["done"]:
            logger.info(
                "%s/%s on %s (%s)",
                namespace,
                service,
                want_image,
                ",".join(str(row["pod"]) for row in last["on_target"]),  # type: ignore[index]
            )
            return
        pulling_target = [row for row in last["pulling"] if row["image"] == want_image]  # type: ignore[index]
        if pulling_target:
            raise BuildError(
                f"{namespace}/{service} ImagePullBackOff after publish — {want_image} did not reach "
                f"the node that scheduled the new pod: {pulling_target}"
            )
        time.sleep(5)
    raise BuildError(f"{namespace}/{service} never reached {want_image} within {timeout:.0f}s: {last}")


def revert(service: str, tag: str, namespace: str, patch: Patch | None = None) -> None:
    """Back to the baseline image, and unset any env the patch introduced.

    Republishes the baseline first, by whichever route this cluster's nodes read (`publish`). On
    kind an unreferenced baseline is garbage-collected inside the node while the patch image runs,
    so `set image` without a reload lands in ImagePullBackOff and the old pod keeps serving. On a
    registry the push is a no-op for an image already there, and cheap. If the docker host has also
    dropped the baseline, it is rebuilt from the pin commit for that one service.

    This has to take the same route as the injection. It did not: the inject path was moved to
    `publish` and this one was left on `load_into_kind`, so a run that injected a patch fault
    perfectly well then failed at teardown with `FileNotFoundError: 'kind'` — and a teardown that
    raises leaves the bundle unsealed and therefore unscoreable, which turns a completed run into
    no run at all.
    """
    target_image = ensure_baseline_image(service, tag)
    logger.info("republishing baseline %s for %s/%s", target_image, namespace, service)
    publish([target_image], namespace)
    if patch:
        for name in patch.env(service):
            kubectl(namespace, "set", "env", f"deployment/{service}", f"{name}-")
    kubectl(namespace, "set", "image", f"deployment/{service}", f"{service}={target_image}")
    logger.info("set %s/%s image=%s (spec only until new pod is Ready)", namespace, service, target_image)


def ensure_worktree(config: CampaignConfig) -> Path:
    """Reuse a live worktree only if it is already the requested ref."""
    if WORKTREE.exists():
        try:
            repo, ref = _source_repository(config)
            current = subprocess.check_output(["git", "-C", str(WORKTREE), "rev-parse", "HEAD"], text=True).strip()
            wanted = subprocess.check_output(
                ["git", "-C", str(repo), "rev-parse", _resolve_source_ref(repo, ref)],
                text=True,
            ).strip()
            if current == wanted:
                reset_worktree()
                return WORKTREE
        except (subprocess.CalledProcessError, FileNotFoundError):
            pass
    return prepare_worktree(config)


def ensure_baseline_image(service: str, tag: str) -> str:
    """Pin image on the docker host, rebuilt from the pin commit if host/kind GC dropped it."""
    target = f"{IMAGE_REPOSITORY}:{tag}-{service}"
    if image_exists(target):
        return target
    commit = json.loads(IMAGE_PIN.read_text())["source_commit"]
    logger.info("baseline %s missing on docker host; rebuilding from %s", target, commit[:12])
    config = CampaignConfig(fork=default_fork(), source_ref=commit, provenance_tags=False)
    prepare_worktree(config)
    built = build_service(Patch(id=tag, patch_file=Path("/dev/null"), services=(service,)), service, config)
    if built != target:
        raise BuildError(f"rebuilt {built}, expected {target}")
    return target


def _roll_out(patch: Patch, config: CampaignConfig) -> dict[str, str]:
    apply_patch(patch)
    images = {service: build_service(patch, service, config) for service in patch.services}
    publish(list(images.values()), config.namespace)
    for service, image in images.items():
        roll(patch, service, image, config.namespace)
        wait_service_on_image(service, image, config.namespace, config.ready_timeout_seconds)
    return images


def build_step(patch: Patch, config: CampaignConfig) -> StepResult:
    """Build, verify and load a patch's images without touching the cluster."""
    reset_worktree()
    if not patch_applies(patch):
        return StepResult(patch.id, patch.services, "skipped", "patch does not apply to the source ref")
    apply_patch(patch)
    images = {service: build_service(patch, service, config) for service in patch.services}
    publish(list(images.values()), config.namespace)
    return StepResult(patch.id, patch.services, "built", images=images)


def inject_live(patch: Patch, config: CampaignConfig) -> StepResult:
    """Build, load, and roll a patch, then wait Ready.

    No hold: the Director owns exposure via `duration_s` / auto-recover. A patch that does not
    apply to the source ref is an error (the schedule asked for it), not a skip.
    """
    ensure_worktree(config)
    reset_worktree()
    if not patch_applies(patch):
        raise BuildError(f"{patch.id}: patch does not apply to the source ref")
    images = _roll_out(patch, config)
    return StepResult(patch.id, patch.services, "applied", images=images)


def recover_live(patch: Patch, namespace: str, ready_timeout: float = 600.0) -> dict[str, str]:
    """Roll every service the patch touched back to the baseline pin.

    Waits until Ready pods run the pin image. Spec-only `set image` is not recovery.
    """
    tag = baseline_tag()
    images: dict[str, str] = {}
    for service in patch.services:
        want = f"{IMAGE_REPOSITORY}:{tag}-{service}"
        logger.info("reverting %s/%s -> %s", namespace, service, want)
        revert(service, tag, namespace, patch)
        wait_service_on_image(service, want, namespace, ready_timeout)
        images[service] = want
    return images


def run_step(patch: Patch, config: CampaignConfig, journal: Path | None = None) -> StepResult:
    """Build, verify, roll, wait Ready, hold. Returns without reverting.

    `journal`, when given, gets the "apply" row the instant roll-out reaches Ready — before the
    hold — so a report computing exposure from apply/revert timestamps sees the real steady-state
    window rather than a duration collapsed to the hold's tail.
    """
    reset_worktree()
    if not patch_applies(patch):
        if journal is not None:
            _journal_event(journal, patch, "skip", config.namespace, error="patch does not apply to the source ref")
        return StepResult(patch.id, patch.services, "skipped", "patch does not apply to the source ref")

    images = _roll_out(patch, config)
    if journal is not None:
        _journal_event(journal, patch, "apply", config.namespace, images=images)
    time.sleep(config.interval_seconds)
    return StepResult(patch.id, patch.services, "applied", images=images)


def new_journal_path() -> Path:
    """One file per invocation of `run()`, so the demo's "newest journal" lookup can never pick up
    a different run's data — the failure mode that made an earlier report read 15 rows for 8
    patches when two campaigns' journals were conflated."""
    DIRECTOR_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return DIRECTOR_DIR / f"patch-campaign-{stamp}.jsonl"


def _journal_event(
    journal: Path,
    patch: Patch,
    phase: str,
    namespace: str,
    *,
    services: tuple[str, ...] = (),
    images: dict[str, str] | None = None,
    status: str = "ok",
    error: str = "",
) -> None:
    """Append one row in Director's own schema (`faults/director.py:_state_payload`), so the
    existing report reader needs no second code path for CLI-driven runs versus schedule runs."""
    now = datetime.now(UTC).isoformat()
    row: dict[str, object] = {
        "kind": "injection",
        "event": phase,
        "shift_s": 0.0,
        "injection_id": str(uuid.uuid4()),
        "problem_id": f"patch-campaign.{patch.id}",
        "fault_key": f"patch.{patch.id}",
        "family": "code-bug",
        "mechanism": "image-roll",
        "binding": {"site": "", "namespace": namespace, "targets": list(services or patch.services)},
        "scheduled_onset_s": None,
        "scheduled_recover_after_s": None,
        "overlap_intent": "independent",
        "status": status,
        "applied_at_shift_s": None,
        "applied_at_utc": now if phase in ("apply", "skip") else None,
        "recovered_at_shift_s": None,
        "recovered_at_utc": now if phase == "revert" else None,
        "error": error or None,
        "plan": {},
        "delta": {"patch_id": patch.id, "services": list(services or patch.services), "images": images or {}},
    }
    with journal.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, sort_keys=True) + "\n")


_HELD: set[str] = set()
"""Which patches this process is holding, by `<namespace>/<patch id>`. See `acquire_lock`.

A set rather than a count, because the releases are not balanced against the acquires. A patch is
acquired once by `PatchFaultInjector.inject_patch` and released in `recover_patch`'s `finally` — and
`harness/continuous.py` retries a failed revert three times, so one hold would be released three
times. A count would reach zero with two other patches still live, unlink the file, and let a second
campaign in through the window this lock exists to close. Discarding an id twice is free.
"""


def acquire_lock(hold: str) -> None:
    """Refuse to start while another campaign is live. Re-entrant within one process.

    Two campaigns against one stack interleave their injects and reverts, and the journal they
    share then reads as one run with impossible exposures — two of those had to be thrown away
    before this existed. A stale lock from a killed run is reclaimed by checking the pid.

    **The exclusion is between processes, and one process holding two patches is not two
    campaigns.** `PatchFaultInjector.inject_patch` takes this lock and does not release it until
    `recover_patch` does, so it is held for as long as the fault is, and a continuous episode holds
    several faults at once by design. Before this was re-entrant the second patch of any episode was
    refused against the episode's *own* pid: the nine-fault Astronomy schedule lost two of its three
    patches, and roughly seventy per cent of every Astronomy storm's patch occurrences would have
    been refused — the category the benchmark exists to measure, thinned by an accident of file
    locking. The harness serialises its own injections and each patch names its own deployments, so
    there is nothing here for a second hold to corrupt.

    Re-entrancy is keyed by hold rather than counted, so the lock is released when the last held
    patch is reverted, not when the first release is called — and a hold released twice, which a
    retried revert does, does not release someone else's.
    """
    if _HELD:
        _HELD.add(hold)
        return
    if LOCK.exists():
        alive = True
        pid: int | None = None
        try:
            pid = int(LOCK.read_text().strip())
            os.kill(pid, 0)
        except (ValueError, ProcessLookupError):
            alive = False
        except PermissionError:
            # The process exists but belongs to someone else, so we may not signal it. That is a
            # live holder, not a stale lock: refusing is the safe reading, and unlinking another
            # user's claim would be the unsafe one.
            pass
        if not alive:
            LOCK.unlink(missing_ok=True)  # the holder is gone; the lock is stale
        elif pid is not None and pid == os.getpid():
            # Our own lock from an earlier life of this module's state — a re-import, or a release
            # that raised. Adopt it rather than refusing ourselves.
            _HELD.add(hold)
            return
        else:
            raise CampaignRunningError(f"another campaign is running (pid {pid}); wait for it or kill it")
    LOCK.write_text(str(os.getpid()))
    _HELD.add(hold)


def release_lock(hold: str) -> None:
    """Give up one hold, and unlink only when this process holds none and owns the file.

    Releasing a hold this process does not have is a no-op, not an error: a retried revert calls
    this once per attempt.
    """
    _HELD.discard(hold)
    if _HELD:
        return
    try:
        owner = int(LOCK.read_text().strip())
    except (FileNotFoundError, ValueError):
        return
    if owner == os.getpid():
        LOCK.unlink(missing_ok=True)


CLI_HOLD = "campaign-cli"
"""The one hold the campaign CLI takes for a whole run, since it walks patches one at a time."""


def run(patches: tuple[Patch, ...], config: CampaignConfig) -> list[StepResult]:
    acquire_lock(CLI_HOLD)
    prepare_worktree(config)
    tag = baseline_tag()
    results: list[StepResult] = []
    # dry-run and build-only never touch the cluster, so there is nothing for a journal to record.
    journal = None if (config.dry_run or config.build_only) else new_journal_path()

    try:
        for index, patch in enumerate(patches, start=1):
            print(f"[{index}/{len(patches)}] {patch.id} -> {', '.join(patch.services)}", flush=True)
            if config.dry_run:
                reset_worktree()
                ok = patch_applies(patch)
                results.append(StepResult(patch.id, patch.services, "applies" if ok else "skipped"))
                print(f"    {'applies' if ok else 'DOES NOT APPLY'}", flush=True)
                continue

            if config.build_only:
                # Pre-warm images so a timed run is not dominated by build time. Without this the
                # holds a campaign is measuring are a rounding error next to compiling eight
                # services, and any interruption loses the whole run rather than one build.
                try:
                    result = build_step(patch, config)
                except BuildError as error:
                    results.append(StepResult(patch.id, patch.services, "failed", str(error)))
                    print(f"    FAILED: {error}", flush=True)
                    continue
                results.append(result)
                print(f"    built: {', '.join(result.images.values()) or '-'}", flush=True)
                continue

            try:
                result = run_step(patch, config, journal)
            except BuildError as error:
                results.append(StepResult(patch.id, patch.services, "failed", str(error)))
                print(f"    FAILED: {error}", flush=True)
                if journal is not None:
                    _journal_event(journal, patch, "apply", config.namespace, status="failed", error=str(error))
                continue

            results.append(result)
            print(f"    {result.status}: {', '.join(result.images.values()) or result.detail or '-'}", flush=True)
            if result.status == "applied" and not config.accumulate:
                for service in patch.services:
                    revert(service, tag, config.namespace, patch)
                    wait_service_on_image(
                        service,
                        f"{IMAGE_REPOSITORY}:{tag}-{service}",
                        config.namespace,
                        config.ready_timeout_seconds,
                    )
                if journal is not None:
                    _journal_event(journal, patch, "revert", config.namespace, images=result.images)
                print("    reverted to baseline", flush=True)
    finally:
        release_lock(CLI_HOLD)
        if journal is not None:
            print(f"\njournal: {journal.relative_to(REPO_ROOT)}", flush=True)

    return results


def fork_built_services() -> set[str]:
    """The services the pin actually built.

    Only these have a `mirage/demo:<tag>-<service>` image to return to. `flagd`, `postgresql` and
    `valkey-cart` carry chart imageOverrides to upstream images, so comparing them against the
    baseline naming marks them drifted forever — and "reverting" one sets a tag that was never
    built, which is how flagd was put into ErrImagePull once.
    """
    return set(json.loads(IMAGE_PIN.read_text())["services"])


def drifted_services(namespace: str, baseline: str) -> list[str]:
    """Fork-built Deployments in a site stack whose image is not the baseline — the control-plane
    view of what a campaign left behind."""
    buildable = fork_built_services()
    payload = json.loads(kubectl(namespace, "get", "deployments", "--output", "json"))
    drifted = []
    for item in payload["items"]:
        if item["metadata"]["name"] not in buildable:
            continue
        name = item["metadata"]["name"]
        for container in item["spec"]["template"]["spec"]["containers"]:
            if container["name"] == name and container["image"] != f"{IMAGE_REPOSITORY}:{baseline}-{name}":
                drifted.append(name)
    return drifted
