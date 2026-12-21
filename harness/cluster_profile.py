"""Point an episode config at one cluster, leaving its schedule untouched.

The configs under `harness/configs/eval/` are generated for kind, where the harness reads telemetry
and the frontend through `kubectl port-forward` on 127.0.0.1. A cluster of real machines publishes
the same backends on node ports instead (`envs/clusters/kubeadm/<name>/profile.yaml`). A profile replaces
exactly what differs between the two:

- the three telemetry URLs and the frontend the probes are fetched from (chosen by the config's
  `namespace`, because one cluster serves several application sites);
- the run and release ids, which gain the profile's suffixes.

The release suffix exists because `releases/<id>/refs.json` is keyed by seed alone. A release shared
by two clusters would hold one null reference for both, and a run on one would be scored against the
other's. With the suffix, a `sremarathon` null renders into `releases/<id>-sremarathon/`.

    uv run python -m harness.cluster_profile --profile sremarathon --config <episode.yaml> --out <out.yaml>
    uv run python -m harness.cluster_profile --profile sremarathon --config <episode.yaml> --shell
"""

from __future__ import annotations

import argparse
import re
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

CLUSTERS_DIR = Path(__file__).resolve().parents[1] / "envs" / "clusters"
PROFILE_DIR = CLUSTERS_DIR / "kubeadm"
"""One directory per cluster of real machines: `<name>/profile.yaml` and the manifests it applies."""
PROFILE_FILE = "profile.yaml"
ENDPOINT_KEYS = ("prometheus_url", "loki_url", "jaeger_url")
ENVIRONMENTS = ("kind", "kubeadm")
TEMPLATE = CLUSTERS_DIR / "cluster-template.yaml"
"""A profile to copy for a new cluster. It sits outside `PROFILE_DIR`, so it is never listed as one."""
PLACEHOLDER = re.compile(r"<[a-z][a-z-]*>")


class ProfileError(ValueError):
    """A profile that cannot be applied, or a config it does not cover."""


@dataclass(frozen=True)
class ClusterProfile:
    name: str
    environment: str
    kube_context: str
    registry: str
    run_id_suffix: str
    release_id_suffix: str
    manifests: tuple[str, ...]
    endpoints: dict[str, str]
    frontends: dict[str, str]


def profile_path(name_or_path: str) -> Path:
    """A bare name resolves to `envs/clusters/kubeadm/<name>/profile.yaml`; anything else is a path."""
    candidate = Path(name_or_path)
    if candidate.suffix in (".yaml", ".yml") or candidate.parent != Path("."):
        return candidate
    return PROFILE_DIR / name_or_path / PROFILE_FILE


def load(name_or_path: str) -> ClusterProfile:
    path = profile_path(name_or_path)
    if not path.is_file():
        known = sorted(p.parent.name for p in PROFILE_DIR.glob(f"*/{PROFILE_FILE}"))
        raise ProfileError(f"no cluster profile {name_or_path!r} (known: {', '.join(known) or 'none'})")
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ProfileError(f"{path}: expected a mapping at the top level")
    try:
        endpoints = {key: str(raw["endpoints"][key]).rstrip("/") for key in ENDPOINT_KEYS}
        frontends = {str(ns): str(url).rstrip("/") for ns, url in raw["frontends"].items()}
        profile = ClusterProfile(
            name=str(raw["name"]),
            environment=str(raw["environment"]),
            kube_context=str(raw["kube_context"]),
            registry=str(raw.get("registry") or ""),
            run_id_suffix=str(raw.get("run_id_suffix") or ""),
            release_id_suffix=str(raw.get("release_id_suffix") or ""),
            manifests=tuple(str(m) for m in raw.get("manifests") or ()),
            endpoints=endpoints,
            frontends=frontends,
        )
    except (KeyError, TypeError, AttributeError) as exc:
        raise ProfileError(f"{path}: missing or malformed field: {exc}") from exc
    if profile.environment not in ENVIRONMENTS:
        raise ProfileError(f"{path}: environment must be one of {ENVIRONMENTS}, not {profile.environment!r}")
    if not profile.kube_context:
        raise ProfileError(f"{path}: kube_context is required, so a run can refuse the wrong cluster")
    unfilled = sorted(set(PLACEHOLDER.findall(yaml.safe_dump(raw))))
    if unfilled:
        # A copy of cluster-template.yaml not yet filled in would otherwise point the run at
        # `http://<node-ip>:30190` and fail only at the first read, after the gate had waited.
        raise ProfileError(f"{path}: template placeholders not filled in: {', '.join(unfilled)}")
    return profile


def _suffixed(value: str, suffix: str) -> str:
    return value if not suffix or value.endswith(suffix) else value + suffix


def apply(config: dict[str, Any], profile: ClusterProfile) -> dict[str, Any]:
    """A copy of `config` reading from `profile`'s cluster. Applying it twice changes nothing more."""
    namespace = config.get("namespace")
    if namespace not in profile.frontends:
        raise ProfileError(
            f"cluster profile {profile.name!r} names no frontend for namespace {namespace!r} "
            f"(it covers: {', '.join(sorted(profile.frontends))})"
        )
    pinned = [p.get("problem_id", "?") for p in config.get("problems") or () if "frontend_url" in p]
    if pinned:
        # A per-problem frontend overrides the config's at load time, so it would keep reading the
        # old cluster. Which listener it meant is not something a profile can know.
        raise ProfileError(f"problems pin their own frontend_url, which a profile cannot remap: {', '.join(pinned)}")
    out = dict(config)
    out.update(profile.endpoints)
    out["frontend_url"] = profile.frontends[namespace]
    out["run_id"] = _suffixed(str(config["run_id"]), profile.run_id_suffix)
    out["release_id"] = _suffixed(str(config["release_id"]), profile.release_id_suffix)
    return out


def base_release_id(release_id: str, profile: ClusterProfile) -> str:
    """The release a suffixed one was derived from — where its route map is seeded from."""
    suffix = profile.release_id_suffix
    return release_id[: -len(suffix)] if suffix and release_id.endswith(suffix) else release_id


def shell_values(profile: ClusterProfile, config: dict[str, Any]) -> dict[str, str]:
    """What run-storm.sh needs to know about the cluster, as shell assignments."""
    return {
        "CLUSTER_NAME": profile.name,
        "CLUSTER_ENVIRONMENT": profile.environment,
        "CLUSTER_KUBE_CONTEXT": profile.kube_context,
        "CLUSTER_REGISTRY": profile.registry,
        "CLUSTER_MANIFESTS": " ".join(profile.manifests),
        "CLUSTER_BASE_RELEASE_ID": base_release_id(str(config["release_id"]), profile),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--profile", required=True, help="a cluster under envs/clusters/kubeadm/, or a profile path")
    parser.add_argument("--config", required=True, help="the episode config to point at the cluster")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--out", help="write the applied config here")
    target.add_argument("--shell", action="store_true", help="print the cluster's shell values for the applied config")
    args = parser.parse_args(argv)
    try:
        profile = load(args.profile)
        config = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
        applied = apply(config, profile)
    except (ProfileError, OSError, yaml.YAMLError) as exc:
        print(f"cluster_profile: {exc}", file=sys.stderr)
        return 2
    if args.out:
        Path(args.out).write_text(yaml.safe_dump(applied, sort_keys=False), encoding="utf-8")
    else:
        for key, value in shell_values(profile, applied).items():
            print(f"{key}={shlex.quote(value)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
