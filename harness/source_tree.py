"""Locate application source trees and inspect their Git state."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
THIRD_PARTY = REPO_ROOT / "third_party"
SERVICES_SOURCE = THIRD_PARTY / "SRE-Marathon-services"
ASTRONOMY_SOURCE = SERVICES_SOURCE / "astronomy-shop"
SOURCE_COMMIT_FILE = "SOURCE_COMMIT"
# Recorded tree id of an export. The file is excluded from the id it records.
SOURCE_TREE_FILE = "SOURCE_TREE"
_EXPORT_META = frozenset({SOURCE_TREE_FILE})
VIEWS_DIR = REPO_ROOT / "runs" / "source-views"

_COMMIT = re.compile(r"^[0-9a-f]{40}$")


class SourceTreeError(RuntimeError):
    """The path is neither a git checkout nor an export that names its commit."""


def astronomy_source() -> Path:
    """The Astronomy Shop fork: `MIRAGE_FORK_REPO`, or the export under third_party/."""
    return Path(os.environ.get("MIRAGE_FORK_REPO", ASTRONOMY_SOURCE))


def services_source() -> Path:
    """The services monorepo (Online Boutique, Train Ticket): `MIRAGE_SERVICES_REPO`, or the export."""
    return Path(os.environ.get("MIRAGE_SERVICES_REPO", SERVICES_SOURCE))


@dataclass(frozen=True)
class SourceTree:
    """A checkout or a vendored export.

    ``dirty`` is False when the files match their recorded state, True when they differ,
    and None when an export has no ``SOURCE_TREE`` file. None means the caller refuses
    the build and any cached view.
    """

    path: Path
    commit: str
    dirty: bool | None
    is_git: bool

    @property
    def short(self) -> str:
        return self.commit[:8]

    @property
    def tag(self) -> str:
        return self.short if self.dirty is False else f"{self.short}-dirty"


def resolve(path: Path, scope: str = ".") -> SourceTree:
    """Read a source tree's commit and whether `scope` (a subdirectory, or the whole tree) is dirty."""
    path = Path(path)
    is_git = (path / ".git").exists()
    marker = path / SOURCE_COMMIT_FILE
    if marker.is_file():
        commit = marker.read_text(encoding="utf-8").strip()
        if not _COMMIT.match(commit):
            raise SourceTreeError(f"{marker} does not hold a 40-hex commit id")
    elif is_git:
        commit = _git(path, "rev-parse", "HEAD")
    else:
        raise SourceTreeError(
            f"{path} is not a git checkout and carries no {SOURCE_COMMIT_FILE} file — "
            "check the fork out there, or export one commit of it and name that commit in the file"
        )
    if is_git:
        dirty: bool | None = bool(_git(path, "status", "--porcelain", "--", scope))
    else:
        dirty = _export_dirty(path)
    return SourceTree(path, commit, dirty, is_git)


def _export_dirty(path: Path) -> bool | None:
    """Whether an export's files differ from ``SOURCE_TREE``. None when that file is absent."""
    expected_path = path / SOURCE_TREE_FILE
    if not expected_path.is_file():
        return None
    expected = expected_path.read_text(encoding="utf-8").strip()
    if not expected:
        return None
    return export_fingerprint(path) != expected


def export_fingerprint(path: Path) -> str:
    """The git tree id of an export, ignoring ``SOURCE_TREE`` itself."""
    target = Path(path).resolve()
    import tempfile

    with tempfile.TemporaryDirectory(prefix="marathon-tree-") as tmp:
        repo = Path(tmp) / "repo"
        _run(["git", "init", "-q", str(repo)])
        base = ["git", "-C", str(repo), f"--work-tree={target}"]
        _run([*base, "add", "-A", "-f", "--", "."])
        for name in sorted(_EXPORT_META):
            _run([*base, "rm", "--cached", "-q", "--ignore-unmatch", "--", name])
        return _run([*base, "write-tree"])


def scope_dirty(tree: SourceTree, subdir: str) -> bool:
    """Whether `subdir` has uncommitted changes.

    An export is judged by its whole-tree fingerprint. Unknown is not clean.
    """
    if tree.is_git:
        return bool(_git(tree.path, "status", "--porcelain", "--", subdir))
    return tree.dirty is not False


def tree_hash(tree: SourceTree, subdir: str) -> str:
    """The git tree id of `subdir` at the tree's commit."""
    if tree.is_git:
        return _git(tree.path, "rev-parse", f"HEAD:{subdir}")
    target = (tree.path / subdir).resolve()
    if not target.is_dir():
        raise SourceTreeError(f"{target} is not a directory of {tree.path}")
    import tempfile

    with tempfile.TemporaryDirectory(prefix="marathon-tree-") as tmp:
        repo = Path(tmp) / "repo"
        _run(["git", "init", "-q", str(repo)])
        base = ["git", "-C", str(repo), f"--work-tree={target}"]
        _run([*base, "add", "-A", "-f", "--", "."])
        return _run([*base, "write-tree"])


def _cached_view_matches(view: Path, tree: SourceTree) -> bool:
    """A cached view is reusable only when it was materialised from this same clean export."""
    commit_file = view / SOURCE_COMMIT_FILE
    if not (view / ".git").is_dir() or not commit_file.is_file():
        return False
    if commit_file.read_text(encoding="utf-8").strip() != tree.commit:
        return False
    expected = tree.path / SOURCE_TREE_FILE
    recorded = view / SOURCE_TREE_FILE
    if not expected.is_file() or not recorded.is_file():
        return False
    return recorded.read_text(encoding="utf-8").strip() == expected.read_text(encoding="utf-8").strip()


def repository(tree: SourceTree) -> Path:
    """A git repository holding the tree's files at HEAD, for worktrees, clones and `git apply`."""
    if tree.is_git:
        return tree.path
    view = VIEWS_DIR / tree.path.name
    if tree.dirty is False and _cached_view_matches(view, tree):
        return view
    shutil.rmtree(view, ignore_errors=True)
    view.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(tree.path, view, symlinks=True, ignore=shutil.ignore_patterns(".git"))
    _run(["git", "init", "-q", str(view)])
    identity = ["-c", "user.name=marathon", "-c", "user.email=marathon@localhost"]
    _run(["git", "-C", str(view), *identity, "add", "-A", "-f", "--", "."])
    _run(["git", "-C", str(view), *identity, "commit", "-q", "-m", f"export of {tree.commit}"])
    return view


def _git(path: Path, *args: str) -> str:
    return _run(["git", "-C", str(path), *args])


def _run(command: list[str]) -> str:
    try:
        completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", check=False)
    except FileNotFoundError as exc:
        raise SourceTreeError("git is not installed") from exc
    if completed.returncode:
        detail = (completed.stderr or completed.stdout).strip().splitlines()[-1:] or ["command failed"]
        raise SourceTreeError(f"{' '.join(command[:3])} …: {detail[0]}")
    return completed.stdout.strip()
