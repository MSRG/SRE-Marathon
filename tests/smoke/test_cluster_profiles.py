"""Every cluster profile under `envs/clusters/kubeadm/` loads and maps the storm configs off 127.0.0.1."""

from pathlib import Path

import yaml

from harness import cluster_profile

REPO = Path(__file__).resolve().parents[2]


def test_cluster_profiles_parse():
    profiles = sorted(cluster_profile.PROFILE_DIR.glob(f"*/{cluster_profile.PROFILE_FILE}"))
    assert profiles
    configs = sorted((REPO / "harness" / "configs" / "eval").glob("storm-*-seed*.yaml"))
    for path in profiles:
        profile = cluster_profile.load(path.parent.name)
        for manifest in profile.manifests:
            assert (REPO / manifest).is_file(), (profile.name, manifest)
        for config_path in configs:
            applied = cluster_profile.apply(yaml.safe_load(config_path.read_text()), profile)
            assert "127.0.0.1" not in applied["frontend_url"], (profile.name, config_path.name)
