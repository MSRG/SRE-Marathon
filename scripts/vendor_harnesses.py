#!/usr/bin/env python3
"""Extract the evaluation-harness vendor drops under third_party/ — stdlib-only, idempotent.

Each drop is a zip archive whose comment is the upstream commit hash it was taken from, or (the
Claude Code and Codex binaries) a single executable pinned by SHA-256. This script verifies the hash
against the expected one, extracts an archive if its tree is not already present, and reports what
it did.
The trees are untracked: they are other projects' releases, obtained from the URLs below and
placed under third_party/ by hand (README.md, step 5); the hash check is what makes the pin real.

`--fetch` downloads a missing archive or binary from the URL recorded here, then runs the same
check; a download that does not match its pin is deleted and reported, so fetching never weakens
the pin, it only saves the copy step.

Usage: python3 scripts/vendor_harnesses.py [--check] [--fetch] [name ...]
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

VENDOR_DIR = Path(__file__).resolve().parent.parent / "third_party"


@dataclass(frozen=True)
class Drop:
    """One vendor archive: the zip that arrived, the tree it extracts to, and its provenance."""

    name: str
    archive: str
    tree: str
    upstream: str
    commit: str
    used_for: str
    source: str = ""
    """Where the archive is downloaded from, when the drop is cut from a published release rather
    than a branch snapshot: the release's own source archive, which GitHub cuts from the tag."""


@dataclass(frozen=True)
class Binary:
    """One vendored executable: the file that arrived, where it was published, and its SHA-256."""

    name: str
    path: str
    upstream: str
    sha256: str
    used_for: str
    member: str = ""
    """When `upstream` is a tar.gz rather than the bare executable: the member inside it to keep."""


BINARIES: tuple[Binary, ...] = (
    Binary(
        name="claude-code",
        path="claude-code-2.1.273/claude",
        upstream="https://downloads.claude.ai/claude-code-releases/2.1.273/linux-x64/claude",
        sha256="6c752e2cc7c110c9df15f26d8d134d438c5ae95dbd610efc1a308bf7f9c5f6c1",
        used_for="the Claude Code baseline, through the adapter in baselines/claudecode",
    ),
    Binary(
        name="codex",
        path="codex-bin-0.154.0/codex-x86_64-unknown-linux-musl",
        # The asset is a tar.gz holding this one file; the hash is the extracted binary's.
        upstream="https://github.com/openai/codex/releases/download/rust-v0.154.0/codex-x86_64-unknown-linux-musl.tar.gz",
        member="codex-x86_64-unknown-linux-musl",
        sha256="3188814c35471432d4123203e0eb38e5bddc60226e3d7ddf0e59e649ea140022",
        used_for="the Codex baseline, through the adapter in baselines/codex; the image installs this "
        "binary, and nothing in the repository builds Codex from source",
    ),
)


DROPS: tuple[Drop, ...] = (
    Drop(
        name="sregym",
        archive="SREGym-main.zip",
        tree="sregym",
        upstream="https://github.com/SREGym/SREGym",
        commit="ba07faf1a322f9b6d4a279643bb796aa2f36f64b",
        used_for="the MCP server and the agent container images; tracked in-tree, so nothing to fetch",
    ),
    Drop(
        name="opensre",
        archive="opensre-0.1.2026.9.12.zip",
        tree="opensre-0.1.2026.9.12",
        upstream="https://github.com/Tracer-Cloud/opensre",
        commit="27a492b1e5c97343ac7701ec45b5aa4c2b8d27e0",
        used_for="the OpenSRE baseline, through the adapter in baselines/opensre",
        # Release v0.1.2026.9.12: https://github.com/Tracer-Cloud/opensre/releases/tag/v0.1.2026.9.12
        source="https://github.com/Tracer-Cloud/opensre/archive/refs/tags/v0.1.2026.9.12.zip",
    ),
    Drop(
        name="keep",
        archive="keep-0.54.3.zip",
        tree="keep-0.54.3",
        upstream="https://github.com/keephq/keep",
        commit="118b2dc0c7a45f8a22b6317b983cdba6f5b54b5e",
        used_for="the Keep rows keep-rules and keep-agent: its rules engine and workflow manager run inside the agent image",
        # Release v0.54.3: https://github.com/keephq/keep/releases/tag/v0.54.3
        source="https://github.com/keephq/keep/archive/refs/tags/v0.54.3.zip",
    ),
)


def archive_commit(path: Path) -> str:
    """The upstream commit hash a GitHub zip records in its archive comment."""
    with zipfile.ZipFile(path) as archive:
        return archive.comment.decode("utf-8", "replace").strip()


def download(url: str, target: Path) -> None:
    """Fetch `url` into `target`, whole or not at all. The caller verifies what arrived."""
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    request = urllib.request.Request(url, headers={"User-Agent": "SRE-Marathon vendor_harnesses"})
    try:
        with urllib.request.urlopen(request, timeout=600) as response, partial.open("wb") as out:
            shutil.copyfileobj(response, out)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    os.replace(partial, target)


def fetch_binary(binary: Binary, path: Path) -> None:
    """Download the executable to `path`: the published file itself, or one member of a tar.gz."""
    if not binary.member:
        download(binary.upstream, path)
    else:
        with tempfile.TemporaryDirectory(prefix="vendor-") as scratch:
            asset = Path(scratch) / "asset.tar.gz"
            download(binary.upstream, asset)
            with tarfile.open(asset) as tar:
                member = tar.extractfile(binary.member)
                if member is None:
                    raise OSError(f"{binary.upstream} holds no member {binary.member!r}")
                path.parent.mkdir(parents=True, exist_ok=True)
                with member, path.open("wb") as out:
                    shutil.copyfileobj(member, out)
    path.chmod(0o755)


def process(drop: Drop, check_only: bool, fetch: bool = False) -> tuple[bool, str]:
    """Verify and extract one drop. Returns (ok, one-line report)."""
    archive = VENDOR_DIR / drop.archive
    tree = VENDOR_DIR / drop.tree

    fetched = False
    if not archive.exists():
        if tree.exists():
            return True, f"{drop.name}: tree present, archive gone (nothing to verify)"
        if not (fetch and drop.source):
            where = f"; download {drop.source}" if drop.source else ""
            return False, f"{drop.name}: missing {archive}{where} — README.md, step 5"
        try:
            download(drop.source, archive)
        except OSError as exc:
            return False, f"{drop.name}: fetching {drop.source} failed: {exc}"
        fetched = True

    try:
        found = archive_commit(archive)
    except zipfile.BadZipFile:
        found = ""
    if found != drop.commit:
        if fetched:
            archive.unlink()
            return False, f"{drop.name}: the download is commit {found or '(none)'}, expected {drop.commit} — deleted"
        return False, f"{drop.name}: {drop.archive} is commit {found or '(none)'}, expected {drop.commit}"

    if tree.exists():
        return True, f"{drop.name}: already extracted at {tree.relative_to(VENDOR_DIR.parent)}"
    if check_only:
        return True, f"{drop.name}: archive verified, not extracted"

    with zipfile.ZipFile(archive) as opened:
        opened.extractall(VENDOR_DIR)
    return True, f"{drop.name}: extracted to {tree.relative_to(VENDOR_DIR.parent)}"


def check_binary(binary: Binary, fetch: bool = False) -> tuple[bool, str]:
    """Verify one vendored executable against its published hash. Nothing to extract."""
    path = VENDOR_DIR / binary.path
    fetched = False
    if not path.exists():
        if not fetch:
            return (
                False,
                f"{binary.name}: missing {path}; download {binary.upstream} — README.md, step 5",
            )
        try:
            fetch_binary(binary, path)
        except (OSError, tarfile.TarError) as exc:
            return False, f"{binary.name}: fetching {binary.upstream} failed: {exc}"
        fetched = True
    found = hashlib.sha256(path.read_bytes()).hexdigest()
    if found != binary.sha256:
        if fetched:
            path.unlink()
            return False, f"{binary.name}: the download is sha256 {found}, expected {binary.sha256} — deleted"
        return False, f"{binary.name}: {binary.path} is sha256 {found}, expected {binary.sha256}"
    return True, f"{binary.name}: {binary.path} verified"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("names", nargs="*", help="drops to process (default: all)")
    parser.add_argument("--check", action="store_true", help="verify only, extract nothing")
    parser.add_argument(
        "--fetch",
        action="store_true",
        help="download a missing archive or binary from its recorded URL before verifying; a download "
        "that does not match its pin is deleted",
    )
    args = parser.parse_args()

    selected = [d for d in DROPS if not args.names or d.name in args.names]
    binaries = [b for b in BINARIES if not args.names or b.name in args.names]
    unknown = set(args.names) - {d.name for d in DROPS} - {b.name for b in BINARIES}
    if unknown:
        parser.error(f"unknown drop(s): {', '.join(sorted(unknown))}")

    failures = 0
    for drop in selected:
        ok, report = process(drop, args.check, args.fetch)
        print(f"{'ok  ' if ok else 'FAIL'} {report}")
        failures += not ok
    for binary in binaries:
        ok, report = check_binary(binary, args.fetch)
        print(f"{'ok  ' if ok else 'FAIL'} {report}")
        failures += not ok
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
