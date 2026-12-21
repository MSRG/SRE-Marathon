"""Read an explicitly selected workload/container without changing targets on failure."""

from collections.abc import Callable

from harness.errors import EpisodeError
from harness.kube_reads import read


def logs(
    kubectl: Callable[[tuple[str, ...]], str],
    *,
    namespace: str,
    kind: str,
    name: str,
    lines: int,
    container: str | None,
    previous: bool,
) -> dict:
    argv = ("logs", f"{kind}/{name}", "--namespace", namespace, f"--tail={lines}")
    if container is not None:
        argv += (f"--container={container}",)
    if previous:
        argv += ("--previous",)
    try:
        return {"stdout": read(kubectl, argv)}
    except Exception as exc:
        detail = str(exc)
        hint = ""
        if "previous terminated container" in detail.lower():
            hint = (
                "No previous instance is available for this container in this Pod; omit previous or inspect its status."
            )
        elif "PodInitializing" in detail:
            hint = (
                "Use kubectl_list(kind=pod) to inspect init_containers and initContainerStatuses; "
                "then query_logs(kind=pod, name=<observed Pod>, container=<observed init container>). "
                "Use previous=true only if that container has a previous instance."
            )
        elif any(token in detail for token in ("ContainerCreating", "ImagePullBackOff", "ErrImagePull")):
            hint = "Inspect the Pod with kubectl_describe and its events; a container that has not started may have no logs."
        elif "timed out waiting for the condition" in detail:
            hint = (
                "Discover current Pods with kubectl_list, inspect their status, and select an explicit Pod/container."
            )
        if hint:
            raise EpisodeError(f"{detail}\n{hint}") from exc
        raise
