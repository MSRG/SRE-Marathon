"""Manage incident-specific source inspection, patches, and repair submissions."""

from __future__ import annotations

import hashlib
import logging
import os
import shlex
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from harness import source_tree
from harness.app_source import AppSource, AppSourceError, SourceView, for_namespace
from harness.errors import HarnessError
from harness.image_builder import ImageBuildError, ServiceImageBuilder
from harness.patch_format import diagnostics as patch_diagnostics
from harness.rollout import Rollout

logger = logging.getLogger("marathon.harness.source_changes")

MAX_FILE_CHARS = 50_000
MAX_PATCH_CHARS = 100_000
MAX_SEARCH_MATCHES = 50


class SourceChangeError(HarnessError):
    """A source workspace operation could not be completed safely."""


@dataclass
class _IncidentWorkspace:
    temporary: tempfile.TemporaryDirectory[str]
    root: Path
    """The clone: the tree the image builder reads provenance from."""
    source: Path
    """The application's directory inside the clone: where patches apply and diffs are taken."""


@dataclass
class SourceChangeManager:
    """The source tools of one episode, acting on the application its namespace names."""

    profile: AppSource
    namespace: str
    rollout: Rollout
    view: SourceView = field(init=False, repr=False)
    _workspaces: dict[str, _IncidentWorkspace] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        self.view = SourceView(self.profile)

    @classmethod
    def configured(cls, namespace: str) -> SourceChangeManager:
        try:
            profile = for_namespace(namespace)
        except AppSourceError as exc:
            raise SourceChangeError(str(exc)) from exc
        return cls(profile=profile, namespace=namespace, rollout=Rollout(repository=profile.image_repository))

    def _require_writable(self) -> None:
        if not self.profile.writable:
            raise SourceChangeError(f"source changes are not available in {self.namespace}; its source is read-only")

    def _repository(self) -> Path:
        """The git repository a workspace clones and an unpatched build reads: the checkout itself, or the repository `source_tree` materialises once for an export."""
        self._require_writable()
        try:
            return source_tree.repository(self.profile.tree())
        except (AppSourceError, source_tree.SourceTreeError) as exc:
            raise SourceChangeError(f"could not create an isolated source workspace: {exc}") from exc

    def _service_root(self, service: str) -> Path:
        try:
            return self.view.service_root(service)
        except AppSourceError as exc:
            raise SourceChangeError(str(exc)) from exc

    def _paths(self, service: str, path: str) -> dict:
        supported = self.profile.writable and self.profile.services_dir == "src"
        return {
            "path": path,
            "read_path": path,
            "patch_path": f"src/{service}/{path}" if supported else None,
            "patch_supported": supported,
        }

    def list_files(self, service: str, directory: str = ".", limit: int = 100) -> dict:
        root = self._service_root(service)
        candidate = PurePosixPath(directory)
        if candidate.is_absolute() or ".." in candidate.parts:
            raise ValueError("directory must be relative to the service source directory")
        selected = root.joinpath(*candidate.parts).resolve()
        if not selected.is_relative_to(root) or not selected.is_dir():
            raise ValueError(f"no such service source directory: {directory}")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit must be an integer between 1 and 200")
        excluded = {".git", "node_modules", "bin", "obj", "build"}
        if any(part in excluded for part in (*candidate.parts, *selected.relative_to(root).parts)):
            raise ValueError("directory is excluded from source discovery")
        files = []
        for current, dirs, names in os.walk(selected, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d not in excluded and not (Path(current) / d).is_symlink())
            for name in sorted(names):
                if name in excluded:
                    continue
                path = Path(current) / name
                if not path.is_file() or not path.resolve().is_relative_to(root):
                    continue
                if len(files) == limit:
                    return {"service": service, "directory": directory, "files": files, "truncated": True}
                files.append(self._paths(service, path.relative_to(root).as_posix()))
        return {"service": service, "directory": directory, "files": files, "truncated": False}

    def search(self, service: str, query: str) -> dict:
        root = self._service_root(service)
        if not query or len(query) > 200:
            raise ValueError("query must contain between 1 and 200 characters")
        needle = query.casefold()
        matches: list[dict] = []
        for path in sorted(root.rglob("*")):
            if not path.is_file() or any(part in {"node_modules", "bin", "obj", "build"} for part in path.parts):
                continue
            if not path.resolve().is_relative_to(root):
                continue
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except (OSError, UnicodeDecodeError):
                continue
            for line_number, line in enumerate(lines, 1):
                if needle in line.casefold():
                    matches.append(
                        {
                            **self._paths(service, path.relative_to(root).as_posix()),
                            "line": line_number,
                            "text": line[:500],
                        }
                    )
                    if len(matches) == MAX_SEARCH_MATCHES:
                        return {"service": service, "matches": matches, "truncated": True}
        return {"service": service, "matches": matches, "truncated": False}

    def read(self, service: str, relative_path: str) -> dict:
        root = self._service_root(service)
        try:
            path = self._safe_file(root, relative_path)
        except ValueError as exc:
            raise ValueError(
                f"{exc}. Use list_source_files(service={service!r}) to discover read_path; "
                "read_file paths are relative to this service, not the application root."
            ) from exc
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"{relative_path} is not a UTF-8 text file") from exc
        if len(content) > MAX_FILE_CHARS:
            raise ValueError(f"{relative_path} exceeds the {MAX_FILE_CHARS} character read limit")
        return {"service": service, **self._paths(service, relative_path), "content": content}

    def propose_patch(self, service: str, patch: str, incident_id: str) -> dict:
        self._require_writable()
        self.profile.require_service(service)
        if not patch or len(patch) > MAX_PATCH_CHARS:
            raise ValueError(f"patch must contain between 1 and {MAX_PATCH_CHARS} characters")
        changed = _patch_paths(patch)
        new_files = _new_patch_files(patch)
        prefix = PurePosixPath("src", service)
        outside = [path.as_posix() for path in changed if not path.is_relative_to(prefix)]
        if outside:
            raise ValueError(
                f"patch may only modify src/{service}/: {', '.join(outside)}. "
                "read_path is service-relative; use patch_path from list_source_files/code_search/read_file "
                f"in diff headers, e.g. a/src/{service}/main.go and b/src/{service}/main.go. "
                "No paths were rewritten and no patch was applied."
            )

        workspace = self._workspace(incident_id)
        # Each proposal replaces the last one for this service. Other services may already have
        # fixes for the same incident, and the resolution snapshot needs those diffs too.
        self._run(
            [
                "git",
                "-C",
                str(workspace.root),
                "restore",
                "--source=HEAD",
                "--staged",
                "--worktree",
                "--",
                self._in_tree("src", service),
            ],
            error="could not reset the incident source workspace",
        )
        service_root = (workspace.source / "src" / service).resolve()
        if not service_root.is_dir():
            raise SourceChangeError(f"source directory for {service} does not exist")
        for path in changed:
            relative_path = path.relative_to(prefix).as_posix()
            if path in new_files:
                destination = service_root / relative_path
                if (
                    ".git" in (part.casefold() for part in path.parts)
                    or destination.exists()
                    or destination.is_symlink()
                    or not destination.resolve().is_relative_to(service_root)
                ):
                    raise ValueError(f"unsafe new source file: {relative_path}")
            else:
                self._safe_file(service_root, relative_path)
        self._git_apply(workspace.root, patch, check=True)
        self._git_apply(workspace.root, patch, check=False)
        checked = self._run(
            ["git", "-C", str(workspace.root), "diff", "--check", "HEAD"],
            error="patched source failed git diff --check",
        )
        if checked.stdout.strip():
            raise SourceChangeError(checked.stdout.strip())
        return {
            "service": service,
            "changed_files": [path.as_posix() for path in changed],
            "patch_id": hashlib.sha256(patch.encode()).hexdigest()[:12],
        }

    def build(self, service: str, incident_id: str) -> dict:
        self._require_writable()
        workspace = self._workspaces.get(incident_id)
        root = workspace.root if workspace else self._repository()
        diff = self._run(
            [
                "git",
                "-C",
                str(root),
                "diff",
                "--binary",
                *self._relative(),
                "HEAD",
                "--",
                self._in_tree("src", service),
            ],
            error=f"cannot read the proposed patch for {service}",
        ).stdout
        try:
            commit = source_tree.resolve(root, scope=self.profile.subdir or ".").commit
        except source_tree.SourceTreeError as exc:
            raise SourceChangeError(f"cannot resolve source commit: {exc}") from exc
        version = commit[:8]
        if diff:
            version = f"{version}-patch-{hashlib.sha256(diff.encode()).hexdigest()[:8]}"
        try:
            result = ServiceImageBuilder(root, self.profile).build(service, allow_dirty=bool(diff), version=version)
        except ImageBuildError as exc:
            raise SourceChangeError(str(exc)) from exc
        result["patched"] = bool(diff)
        return result

    def submit(
        self,
        service: str,
        patch: str,
        incident_id: str,
        on_rollout: Callable[[str], None] = lambda _kind: None,
    ) -> dict:
        """Carry one diff all the way into the running system, and stop at the first step that fails."""
        proposal = self.propose_patch(service, patch, incident_id)
        built = self.build(service, incident_id)
        if not built.get("patched"):
            raise SourceChangeError(f"the built image for {service} carries no patch; nothing to submit")
        image = str(built["image"])
        route = self.rollout.publish([image])
        logger.info("submitting %s to %s/%s (%s)", image, self.namespace, service, route)
        on_rollout("rollout_started")
        container = self.profile.container(service)
        self.rollout.roll(service, image, self.namespace, container)
        status = self.rollout.wait_service_on_image(service, image, self.namespace, container)
        on_rollout("rollout_complete")
        return {
            **proposal,
            "image": image,
            "image_id": built["image_id"],
            "source_commit": built["source_commit"],
            "published": route,
            "namespace": self.namespace,
            "serving_pods": [str(row["pod"]) for row in status["on_target"]],
        }

    def culprit_diff(self, incident_id: str | None) -> str | None:
        """What this incident's workspace has changed under `src/`, in unified format."""
        workspace = self._workspaces.get(incident_id or "")
        if workspace is None:
            return None
        return (
            self._run(
                ["git", "-C", str(workspace.root), "diff", *self._relative(), "HEAD", "--", self._in_tree("src")],
                error=f"cannot read the source diff for incident {incident_id}",
            ).stdout
            or None
        )

    def close(self) -> None:
        for workspace in self._workspaces.values():
            workspace.temporary.cleanup()
        self._workspaces.clear()
        self.view.close()

    def _workspace(self, incident_id: str) -> _IncidentWorkspace:
        if incident_id in self._workspaces:
            return self._workspaces[incident_id]
        origin = self._repository()
        temporary = tempfile.TemporaryDirectory(prefix="marathon-source-")
        root = Path(temporary.name) / "source"
        try:
            self._run(
                ["git", "clone", "--shared", "--quiet", str(origin), str(root)],
                error="could not create an isolated source workspace",
            )
        except Exception:
            temporary.cleanup()
            raise
        workspace = _IncidentWorkspace(temporary=temporary, root=root, source=self.profile.application_dir(root))
        self._workspaces[incident_id] = workspace
        return workspace

    @staticmethod
    def _run(command: list[str], *, error: str, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
        try:
            completed = subprocess.run(
                command,
                input=input_text,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=120,
                check=False,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
            raise SourceChangeError(error) from exc
        if completed.returncode:
            detail = completed.stderr.strip().splitlines()[-1:] or completed.stdout.strip().splitlines()[-1:]
            raise SourceChangeError(f"{error}: {detail[0] if detail else 'command failed'}")
        return completed

    def _git_apply(self, root: Path, patch: str, *, check: bool) -> None:
        # Always from the clone root.
        command = ["git", "-C", str(root), "apply", "--index", "--whitespace=error-all"]
        if self.profile.subdir:
            command.append(f"--directory={self.profile.subdir}")
        if check:
            command.append("--check")
        command.append("-")
        # Diagnose before application, but Git remains authoritative: hints must not reject valid diffs.
        hints = patch_diagnostics(patch) if check else []
        try:
            self._run(command, input_text=patch, error="patch does not apply cleanly")
        except SourceChangeError as exc:
            if not hints:
                raise
            raise SourceChangeError(
                f"{exc}\nUnified diff diagnostics:\n- "
                + "\n- ".join(hints)
                + "\nRegenerate the diff using the observed source and correct these issues. "
                "Changing the text after @@ does not fix the line counts. "
                "The patch text was not rewritten; the rejected patch was not applied."
            ) from exc

    def _in_tree(self, *parts: str) -> str:
        """A pathspec from the clone root to something inside the application."""
        return "/".join(part for part in (self.profile.subdir, *parts) if part)

    def _relative(self) -> list[str]:
        """Diff paths read `src/<service>/…` whether the application is the tree or one directory of it."""
        return [f"--relative={self.profile.subdir}/"] if self.profile.subdir else []

    @staticmethod
    def _safe_file(root: Path, relative_path: str) -> Path:
        candidate = PurePosixPath(relative_path)
        if candidate.is_absolute() or not candidate.parts or ".." in candidate.parts:
            raise ValueError("path must be relative to the service source directory")
        path = (root / Path(*candidate.parts)).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError(f"no such service source file: {relative_path}")
        return path


@dataclass
class LazySourceChanges:
    """A ``SourceChangeManager`` built on first use, not at episode start."""

    namespace: str
    _manager: SourceChangeManager | None = field(default=None, init=False, repr=False)

    def _ensure(self) -> SourceChangeManager:
        if self._manager is None:
            self._manager = SourceChangeManager.configured(self.namespace)
        return self._manager

    def list_files(self, service: str, directory: str = ".", limit: int = 100) -> dict:
        return self._ensure().list_files(service, directory, limit)

    def search(self, service: str, query: str) -> dict:
        return self._ensure().search(service, query)

    def read(self, service: str, relative_path: str) -> dict:
        return self._ensure().read(service, relative_path)

    def propose_patch(self, service: str, patch: str, incident_id: str) -> dict:
        return self._ensure().propose_patch(service, patch, incident_id)

    def build(self, service: str, incident_id: str) -> dict:
        return self._ensure().build(service, incident_id)

    def submit(
        self,
        service: str,
        patch: str,
        incident_id: str,
        on_rollout: Callable[[str], None] = lambda _kind: None,
    ) -> dict:
        return self._ensure().submit(service, patch, incident_id, on_rollout)

    def culprit_diff(self, incident_id: str | None) -> str | None:
        """None when no source tool was ever used, which is when there is no workspace to read."""
        return None if self._manager is None else self._manager.culprit_diff(incident_id)

    def close(self) -> None:
        if self._manager is not None:
            self._manager.close()


def _patch_paths(patch: str) -> tuple[PurePosixPath, ...]:
    paths: list[PurePosixPath] = []
    for line in patch.splitlines():
        if line == "GIT binary patch":
            raise ValueError("binary patches are not supported")
        if line.startswith(("old mode ", "new mode ", "deleted file mode ")):
            raise ValueError("patches may not delete files or change file modes")
        if line.startswith("diff --git "):
            parts = shlex.split(line)
            if len(parts) != 4:
                raise ValueError("invalid diff --git header")
            for raw in parts[2:]:
                _append_patch_path(paths, raw)
            continue
        if not line.startswith(("--- ", "+++ ")):
            continue
        raw = line[4:].split("\t", 1)[0].strip()
        if raw == "/dev/null":
            if line.startswith("+++ "):
                raise ValueError("patches may not delete files")
            continue
        _append_patch_path(paths, raw)
    if not paths:
        raise ValueError("patch contains no unified-diff file headers")
    return tuple(paths)


def _new_patch_files(patch: str) -> set[PurePosixPath]:
    paths = set()
    destination = None
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            parts = shlex.split(line)
            destination = parts[3] if len(parts) == 4 else None
        elif line.startswith("new file mode "):
            if line != "new file mode 100644" or not destination:
                raise ValueError("new files must be regular non-executable text files")
            normalized: list[PurePosixPath] = []
            _append_patch_path(normalized, destination)
            paths.add(normalized[0])
    return paths


def _append_patch_path(paths: list[PurePosixPath], raw: str) -> None:
    if raw.startswith(("a/", "b/")):
        raw = raw[2:]
    path = PurePosixPath(raw)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise ValueError(f"unsafe patch path: {raw}")
    if path not in paths:
        paths.append(path)
