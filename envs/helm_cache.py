"""Resolve pinned repository charts to digest-checked local archives."""

import hashlib
import logging
import os
import subprocess
import tarfile
import tempfile
from pathlib import Path

import yaml

LOG = logging.getLogger(__name__)


def resolve_chart(chart: str, version: str) -> str:
    """Use only archives matching both repository SHA-256 and Chart.yaml identity.

    A missing index/digest cannot establish a trusted cache hit: refresh that
    repository first. Downloads are staged and validated before atomic publication.
    """
    repo, name = chart.split("/", 1)
    cache = Path(
        os.environ.get(
            "HELM_REPOSITORY_CACHE",
            str(Path(os.environ.get("HELM_CACHE_HOME", Path.home() / ".cache/helm")) / "repository"),
        )
    )
    cache.mkdir(parents=True, exist_ok=True)
    index = cache / f"{repo}-index.yaml"

    def entry():
        try:
            data = yaml.load(index.read_text(), Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
            return next(row for row in data["entries"][name] if str(row["version"]) == version)
        except (OSError, ValueError, KeyError, TypeError, StopIteration, yaml.YAMLError):
            return None

    row = entry()
    if not row or not row.get("digest"):
        subprocess.run(["helm", "repo", "update", repo], check=True)
        row = entry()
    if not row or not row.get("digest"):
        raise RuntimeError(f"No repository digest for {chart} version {version}")
    digest = str(row["digest"]).removeprefix("sha256:")
    expected_name = str(row.get("name", name))

    def valid(path):
        try:
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                return False
            with tarfile.open(path, "r:gz") as archive:
                member = archive.extractfile(f"{expected_name}/Chart.yaml")
                metadata = yaml.safe_load(member) if member else {}
                return metadata.get("name") == expected_name and str(metadata.get("version")) == version
        except (OSError, KeyError, ValueError, AttributeError, tarfile.TarError, yaml.YAMLError):
            return False

    destination = cache / f"{name}-{version}.tgz"
    for candidate in dict.fromkeys([destination, *cache.glob(f"{name}*{version}.tgz")]):
        if valid(candidate):
            LOG.info("Using verified chart cache: %s", candidate)
            return str(candidate)
    LOG.warning("Chart cache missing or invalid; downloading %s version %s", chart, version)
    with tempfile.TemporaryDirectory(prefix="chart-", dir=cache) as staging:
        subprocess.run(["helm", "pull", chart, "--version", version, "--destination", staging], check=True)
        downloads = list(Path(staging).glob("*.tgz"))
        if len(downloads) != 1 or not valid(downloads[0]):
            raise RuntimeError(f"Downloaded chart failed digest/name/version validation: {chart} {version}")
        os.replace(downloads[0], destination)
    return str(destination)
