"""Pin Train Ticket's images and load them into kind.

There is no rebuild and no services-repository branch: the images are upstream's
(`codewisdom/ts-<name>:<tag>`), plus the infrastructure, the javaagent, and Locust. What makes
the deployment reproducible is `image-pin.json`: the manifests' tree hash at the monorepo
commit, and for every image reference its registry digest and local image id. Manifests keep
referencing tags with `IfNotPresent`, because an image loaded into kind cannot be resolved by
its registry digest.

A pin already in the tree is the source of truth on a fresh machine. Pulling then fetches each
`name@digest` and tags it with the name the manifests use, including when the registry tag has
since moved. Tags are resolved only when no pin exists yet, and a tag whose digest has moved
since that pin was written is refused rather than silently re-pinned. Delete the pin only to
re-pin on purpose.

Pulling skips an image the host already holds at the pinned digest. Loading copies the images
into the zone's workers one at a time, skipping what a worker already holds, so an interrupted
load resumes where it stopped on a host whose I/O pressure has killed loads before. Eight of
upstream's images (the `1.0.1` tags) cannot be exported by this Docker at all ("does not provide
the specified platform", reproducible after a fresh pull); those the workers pull by the pinned
digest themselves. `--pull-only` pulls without touching the cluster; `--load-only` copies the
pinned images in later; `--registry HOST` retags and pushes instead of loading, and the registry
becomes a prefix `deploy.py` puts on every image reference.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import manifests

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from faults.app_inventory import deployment_sites  # noqa: E402

PROFILE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(PROFILE_DIR.parents[2]))
from harness import source_tree  # noqa: E402 — a checkout or an export, see its docstring

IMAGE_PIN = PROFILE_DIR / "image-pin.json"
DEFAULT_CHECKOUT = source_tree.SERVICES_SOURCE
SOURCE_SUBDIR = "train-ticket"
CLUSTER = "mirage"
PLATFORM = "linux/amd64"
EXTRA_IMAGES = (
    manifests.MYSQL_IMAGE,
    manifests.NACOS_IMAGE,
    manifests.RABBITMQ_IMAGE,
    manifests.JAVA_AGENT_IMAGE,
    manifests.LOCUST_IMAGE,
)


class PinError(RuntimeError):
    """The pin cannot be written or honoured."""


def image_references(upstream: manifests.Upstream) -> list[str]:
    """Every image the rendered application runs: the kept upstream Deployments' plus ours."""
    application = {
        deployment["spec"]["template"]["spec"]["containers"][0]["image"]
        for deployment in upstream.deployments
        if deployment["metadata"]["name"] not in manifests.ORPHANS
    }
    return [*sorted(application), *EXTRA_IMAGES]


def present(reference: str) -> bool:
    return subprocess.run(["docker", "image", "inspect", reference], capture_output=True).returncode == 0


def repository_name(reference: str) -> str:
    """The reference without its tag, so a pin can pull ``name@digest``."""
    name, separator, tag = reference.rpartition(":")
    if not separator or "/" in tag:
        return reference
    return name


def digest_ref(reference: str, digest: str) -> str:
    return f"{repository_name(reference)}@{digest}"


def pull(references: list[str], pinned: dict[str, object] | None = None) -> None:
    """Pull what the host lacks. An existing pin is fetched by digest, not by its movable tag.

    Docker Hub allows 100 anonymous pulls an hour, so a tag already present is not pulled again.
    A pinned tag present at the wrong digest is replaced: a fresh machine may already have
    resolved the tag.
    """
    pinned_images = pinned.get("images", {}) if pinned else {}
    for reference in references:
        pinned_image = pinned_images.get(reference)
        if pinned_image:
            pull_pinned(reference, pinned_image["digest"])
            continue
        if present(reference):
            continue
        print(f"pulling {reference}", flush=True)
        subprocess.run(["docker", "pull", "--platform", PLATFORM, "--quiet", reference], check=True)


def pull_pinned(reference: str, digest: str) -> None:
    """Point ``reference`` at the digest the pin recorded."""
    if present(reference) and inspect([reference])[reference]["digest"] == digest:
        return
    if present(reference):
        subprocess.run(["docker", "rmi", reference], check=True)
    source = digest_ref(reference, digest)
    print(f"pulling {reference} at pinned {digest}", flush=True)
    subprocess.run(["docker", "pull", "--platform", PLATFORM, "--quiet", source], check=True)
    subprocess.run(["docker", "tag", source, reference], check=True)


def inspect(references: list[str]) -> dict[str, dict[str, str]]:
    """The local image id and the registry digest of every pulled reference."""
    output = subprocess.check_output(
        ["docker", "image", "inspect", "--format", "{{.Id}} {{index .RepoDigests 0}}", *references], text=True
    )
    images = {}
    for reference, line in zip(references, output.splitlines(), strict=True):
        image_id, digest = line.split()
        images[reference] = {"id": image_id, "digest": digest.split("@", 1)[1]}
    return images


def check_unmoved(pin: dict[str, object], images: dict[str, dict[str, str]]) -> None:
    """Refuse to write a pin over an image whose digest is not the one already recorded."""
    pinned = pin.get("images", {})
    moved = [ref for ref, image in images.items() if ref in pinned and pinned[ref]["digest"] != image["digest"]]
    if moved:
        raise PinError(
            f"pulled digest does not match the pin under {', '.join(moved)} — "
            "the pin is pulled by digest; delete it only to re-pin on purpose"
        )


def pin_matches(pin: dict[str, object], images: dict[str, dict[str, str]]) -> bool:
    """Whether ``images`` is the same set of references and digests the pin already records."""
    pinned = pin.get("images", {})
    return set(pinned) == set(images) and all(pinned[ref]["digest"] == image["digest"] for ref, image in images.items())


def zone_nodes(zone: str) -> list[str]:
    """The workers of the zone the profile pins the application to; nothing else needs the images."""
    output = subprocess.check_output(
        ["kubectl", "get", "nodes", "-l", f"{manifests.ZONE_KEY}={zone}", "-o", "jsonpath={.items[*].metadata.name}"],
        text=True,
    )
    return output.split()


def selected_nodes(site: str | None) -> list[str]:
    return [node for binding in deployment_sites(manifests.APP, site) for node in zone_nodes(binding.zone)]


def canonical(reference: str) -> str:
    """The name containerd lists an image under: Docker Hub's implied registry and library spelled out."""
    head = reference.split("/", 1)[0]
    if "/" not in reference:
        return f"docker.io/library/{reference}"
    if "." not in head and ":" not in head:
        return f"docker.io/{reference}"
    return reference


def node_images(node: str) -> set[str]:
    output = subprocess.check_output(
        ["docker", "exec", node, "ctr", "--namespace", "k8s.io", "images", "ls", "-q"], text=True
    )
    return set(output.split())


def node_digest(node: str, reference: str) -> str:
    """The registry digest a worker's containerd recorded for a reference it pulled."""
    command = ["docker", "exec", node, "crictl", "inspecti", canonical(reference)]
    # A tag added with ctr takes a moment to reach the CRI image index.
    for _ in range(10):
        result = subprocess.run(command, capture_output=True, text=True, timeout=15)
        if result.returncode == 0:
            digests = json.loads(result.stdout)["status"]["repoDigests"]
            if not digests:
                raise PinError(f"{node} holds {reference} without a registry digest")
            return digests[0].split("@", 1)[1]
        if "no such image" not in result.stderr:
            break
        time.sleep(1)
    raise PinError(f"{node} cannot inspect {reference}: {result.stderr.strip()}")


def pull_on_nodes(reference: str, digest: str, nodes: list[str]) -> None:
    """The fallback for an image the host's Docker cannot export.

    Each worker pulls the pinned digest, then tags it with the name the manifests use. Pulling the
    tag would follow a registry move the pin exists to ignore.
    """
    source = canonical(digest_ref(reference, digest))
    tagged = canonical(reference)
    for node in nodes:
        subprocess.run(["docker", "exec", node, "crictl", "pull", source], check=True)
        if tagged != source:
            subprocess.run(
                ["docker", "exec", node, "ctr", "--namespace", "k8s.io", "images", "tag", source, tagged],
                check=True,
            )
        got = node_digest(node, reference)
        if got != digest:
            raise PinError(f"{node} pulled {reference} at {got}, not the pinned {digest}")


def load_into_kind(images: dict[str, dict[str, str]], nodes: list[str], cluster: str = CLUSTER) -> None:
    """Copy every pinned image into the workers that lack it: an archive per image, or a pull by the worker.

    The archive is saved for one platform because kind imports with `--all-platforms` and a
    multi-platform index from Docker's containerd store names manifests it does not hold.
    """
    if not nodes:
        raise PinError("no nodes carry the zone label — is the kind cluster up?")
    held = {node: node_images(node) for node in nodes}
    with tempfile.TemporaryDirectory(prefix="tt-images-") as scratch:
        archive = Path(scratch) / "image.tar"
        for reference, image in images.items():
            missing = [node for node in nodes if canonical(reference) not in held[node]]
            if not missing:
                continue
            print(f"loading {reference} into {', '.join(missing)}", flush=True)
            saved = subprocess.run(
                ["docker", "save", "--platform", PLATFORM, "--output", str(archive), reference],
                capture_output=True,
                text=True,
            )
            if saved.returncode != 0:
                print(f"  docker cannot export it ({saved.stderr.strip()}); the workers pull it", flush=True)
                pull_on_nodes(reference, image["digest"], missing)
                continue
            subprocess.run(
                ["kind", "load", "image-archive", "--name", cluster, "--nodes", ",".join(missing), str(archive)],
                check=True,
            )
            archive.unlink()


def push_to_registry(references: list[str], registry: str) -> None:
    for reference in references:
        target = f"{registry}/{reference}"
        subprocess.run(["docker", "tag", reference, target], check=True)
        subprocess.run(["docker", "push", target], check=True)


def pin_payload(checkout: Path, zone: str, registry: str, images: dict[str, dict[str, str]]) -> dict[str, object]:
    tree = source_tree.resolve(checkout, scope=SOURCE_SUBDIR)
    return {
        "_comment": "Generated by pin_images.py — do not hand-edit.",
        # Keep local remotes and account names out of the published pin.
        "source_repository": "SRE-Marathon-services",
        "source_commit": tree.commit,
        "source_subdir": SOURCE_SUBDIR,
        "manifests_tree": source_tree.tree_hash(tree, str(manifests.UPSTREAM_YAMLS)),
        "zone": zone,
        "image_registry": registry,
        "images": images,
    }


def load_pin() -> dict[str, object]:
    if not IMAGE_PIN.is_file():
        raise PinError(f"{IMAGE_PIN} not found — run `uv run python envs/apps/train-ticket/pin_images.py` first")
    return json.loads(IMAGE_PIN.read_text())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=Path(os.environ.get("MIRAGE_SERVICES_REPO", DEFAULT_CHECKOUT)))
    parser.add_argument(
        "--pull-only",
        action="store_true",
        help="pull the pinned digests, or resolve tags when no pin exists; load later with --load-only",
    )
    parser.add_argument("--load-only", action="store_true", help="skip the pull; load the pinned images")
    parser.add_argument("--site", choices=("z-a", "z-b", "both"), help="sites whose workers receive the images")
    parser.add_argument(
        "--registry", default=os.environ.get("MIRAGE_REGISTRY", ""), help="registry the nodes pull from"
    )
    args = parser.parse_args()

    zone = manifests.load_profile()["zone"]
    if args.load_only:
        pin = load_pin()
        if pin["image_registry"]:
            print(f"pin names registry {pin['image_registry']} — nodes pull, nothing to load")
            return
        load_into_kind(pin["images"], selected_nodes(args.site))
        print(f"loaded {len(pin['images'])} pinned images")
        return
    references = image_references(manifests.load_upstream(args.checkout))
    existing = json.loads(IMAGE_PIN.read_text()) if IMAGE_PIN.is_file() else None
    pull(references, existing)
    images = inspect(references)
    if existing:
        check_unmoved(existing, images)
    if not args.pull_only:
        if args.registry:
            push_to_registry(references, args.registry)
        else:
            load_into_kind(images, selected_nodes(args.site))
    if existing and pin_matches(existing, images):
        print(f"{len(images)} images match the pin; left it unchanged")
        return
    payload = pin_payload(args.checkout, zone, args.registry, images)
    IMAGE_PIN.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    print(f"pinned {len(images)} images at manifests tree {payload['manifests_tree'][:8]}")


if __name__ == "__main__":
    main()
