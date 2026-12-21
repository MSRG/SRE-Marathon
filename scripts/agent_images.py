#!/usr/bin/env python3
"""Build the isolated container images agents run in, idempotently.

Each image gets a build context assembled in a temporary directory rather than being built from the
repository root. That is not tidiness: a repository-root context would hand the daemon the bundle
being written, the problem library, and the groundtruth, and a stray COPY would put any of them in
an agent's image. What is not in the context cannot be copied in by mistake.

Usage: python3 scripts/agent_images.py [--list] [name ...]
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TAG = "dev"


@dataclass(frozen=True)
class Image:
    """One image: what it is called, how it is built, and what may go into it."""

    name: str
    dockerfile: str
    context: dict[str, str] = field(default_factory=dict)
    """Where each path in the build context comes from, as ``context path: repository path``."""
    exclude: tuple[str, ...] = ()
    """Directory names to leave out of every copied tree, on top of the byte-code caches."""

    @property
    def tag(self) -> str:
        return f"marathon-agent-{self.name}:{TAG}"


IMAGES: tuple[Image, ...] = (
    Image(
        name="inrepo",
        dockerfile="baselines/images/inrepo.Dockerfile",
        context={"baselines": "baselines"},
    ),
    Image(
        name="orbit",
        dockerfile="baselines/images/orbit.Dockerfile",
        context={
            "baselines": "baselines",
            "requirements.txt": "baselines/images/orbit-requirements.txt",
        },
        exclude=("images",),
    ),
    Image(
        name="keep",
        dockerfile="baselines/images/keep.Dockerfile",
        context={
            "baselines": "baselines",
            "keep": "third_party/keep-0.54.3/keep",
            "requirements.txt": "baselines/images/keep-requirements.txt",
        },
        exclude=("images", "tests"),
    ),
    Image(
        name="opensre",
        dockerfile="baselines/images/opensre.Dockerfile",
        # Installed into the image, never imported by the repository. `.github/` is 150 MB of GIFs
        # and `tests` would install as a top-level package, so both stay out of the context.
        context={"baselines": "baselines", "opensre": "third_party/opensre-0.1.2026.9.12"},
        exclude=("images", ".github", "docs", "tests"),
    ),
    Image(
        name="opsmem",
        dockerfile="baselines/images/opsmem.Dockerfile",
        # The row's frozen long-term-memory seed travels inside `baselines/`, at
        # `baselines/opsmem/seed/`. Its builder lives in `scripts/` and its transcripts in
        # `docs/library/`, so neither can enter an image.
        context={
            "baselines": "baselines",
            "requirements.txt": "baselines/images/opsmem-requirements.txt",
        },
        exclude=("images",),
    ),
    Image(
        name="codex",
        dockerfile="baselines/images/codex.Dockerfile",
        # The Codex drop's prebuilt binary is installed into the image; the source tree is
        # provenance and is not copied. The shim's one dependency comes from the
        # requirements file beside the Dockerfile.
        context={
            "baselines": "baselines",
            "requirements.txt": "baselines/images/codex-requirements.txt",
            "codex": "third_party/codex-bin-0.154.0",
        },
        exclude=("images",),
    ),
    Image(
        name="claudecode",
        dockerfile="baselines/images/claudecode.Dockerfile",
        # The pinned Claude Code binary is copied into the image, never imported by the repository
        # README.md, step 5, says where it comes from.
        context={"baselines": "baselines", "claude": "third_party/claude-code-2.1.273/claude"},
        exclude=("images",),
    ),
)


def build(image: Image) -> None:
    """Assemble this image's context in a temporary directory and build it."""
    with tempfile.TemporaryDirectory(prefix=f"marathon-image-{image.name}-") as raw:
        context = Path(raw)
        ignore = shutil.ignore_patterns("__pycache__", "*.pyc", *image.exclude)
        for destination, source in image.context.items():
            target = context / destination
            target.parent.mkdir(parents=True, exist_ok=True)
            # The exclusions apply to what is under a copied tree, not to the tree itself, so a
            # directory can be left out of one mapping and be the source of another.
            source_path = ROOT / source
            if not source_path.exists():
                raise SystemExit(
                    f"{image.name}: {source} is missing; a vendor drop is obtained and extracted as "
                    "README.md, step 5, describes"
                )
            if source_path.is_dir():
                shutil.copytree(source_path, target, ignore=ignore)
            else:
                shutil.copy(source_path, target)
        shutil.copy(ROOT / image.dockerfile, context / "Dockerfile")
        print(f"--- building {image.tag} from {image.dockerfile}", flush=True)
        subprocess.run(["docker", "build", "-t", image.tag, "."], cwd=context, check=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("names", nargs="*", help="images to build (default: all)")
    parser.add_argument("--list", action="store_true", help="print the images and stop")
    arguments = parser.parse_args(argv)

    known = {image.name: image for image in IMAGES}
    unknown = set(arguments.names) - set(known)
    if unknown:
        parser.error(f"unknown image(s): {', '.join(sorted(unknown))}; known: {', '.join(known)}")
    selected = [known[name] for name in arguments.names] if arguments.names else list(IMAGES)

    if arguments.list:
        for image in selected:
            print(f"{image.name}\t{image.tag}\t{image.dockerfile}")
        return 0

    if shutil.which("docker") is None:
        print("docker is not installed; see README.md, step 0 (the host)", file=sys.stderr)
        return 1
    for image in selected:
        build(image)
    print(f"\nbuilt {len(selected)} image(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
