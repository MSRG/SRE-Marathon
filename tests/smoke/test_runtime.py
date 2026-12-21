"""Offline checks that a checkout can load and start.

These tests do not pin scoring cases, fault behavior, or agent internals. They check that the
published packages import, the stage CLIs answer ``--help``, and the episode configs and releases
shipped in the repository parse.
"""

import importlib
from pathlib import Path

import pytest

from analysis.cli import main as aggregate_main
from faults.director import main as director_main
from harness.__main__ import main as harness_main
from harness.config import load_episode_config
from scoring.cli import main as score_main
from scoring.release import load_release

REPO = Path(__file__).resolve().parents[2]

MODULES = (
    "sregym",
    "scoring",
    "scoring.cli",
    "analysis",
    "analysis.cli",
    "harness",
    "harness.__main__",
    "faults",
    "faults.director",
    "baselines.react.__main__",
    "baselines.rag.__main__",
    "baselines.runbook.__main__",
    "baselines.orbit.__main__",
    "baselines.coca.__main__",
    "baselines.opsmem.__main__",
    "baselines.keep_agent.__main__",
    "baselines.codex.__main__",
    "baselines.claudecode.__main__",
    "baselines.opensre.__main__",
)

ENTRY_POINTS = (
    ("scoring", score_main),
    ("analysis", aggregate_main),
    ("harness", harness_main),
    ("director", director_main),
)


@pytest.mark.parametrize("name", MODULES)
def test_module_imports(name: str):
    importlib.import_module(name)


@pytest.mark.parametrize(("label", "entry"), ENTRY_POINTS, ids=[label for label, _entry in ENTRY_POINTS])
def test_cli_help(label: str, entry, capsys):
    with pytest.raises(SystemExit) as caught:
        entry(["--help"])
    assert caught.value.code == 0, label
    assert capsys.readouterr().out.strip()


def test_episode_configs_parse():
    paths = sorted((REPO / "harness" / "configs" / "eval").glob("*.yaml"))
    assert paths
    for path in paths:
        config = load_episode_config(path)
        assert config.run_id
        assert config.ticks >= 1
        assert config.release_id


def test_releases_parse():
    roots = sorted({path.parent for path in (REPO / "releases").glob("*/release.json")})
    assert roots
    for root in roots:
        release = load_release(root)
        assert release.release_id
        assert release.problems
