"""Default storm entry points name seed 8, and two models cannot share a run id."""

from pathlib import Path

import pytest

from scoring.cli import _write_atomic
from scripts.run_matrix import Cell, require_unique_run_ids

ROOT = Path(__file__).resolve().parents[1]


def _cell(model: str, provider: str = "openai") -> Cell:
    return Cell(
        agent_id="react",
        module="baselines.react",
        provider=provider,
        model=model,
        seed=8,
        image="marathon-agent-inrepo:dev",
    )


def test_two_models_on_one_provider_get_different_run_ids():
    sol = _cell("gpt-5.6-sol")
    luna = _cell("gpt-5.6-luna")
    assert sol.run_id != luna.run_id
    assert "gpt-5-6-sol" in sol.run_id
    assert sol.run_id.endswith("-seed8")


def test_a_shared_run_id_is_refused():
    with pytest.raises(SystemExit, match="shared"):
        require_unique_run_ids([_cell("gpt-5.6-sol"), _cell("gpt-5.6-sol")])


def test_metrics_replace_is_atomic(tmp_path: Path):
    target = tmp_path / "nested" / "metrics.json"
    target.parent.mkdir()
    target.write_text("previous", encoding="utf-8")
    _write_atomic(target, '{"ok": true}\n')
    assert target.read_text(encoding="utf-8") == '{"ok": true}\n'
    assert not (tmp_path / "nested" / "metrics.json.tmp").exists()


def test_a_sealed_bundle_is_rescored_before_the_directory_can_be_removed():
    text = (ROOT / "harness/schedules/run-storm.sh").read_text()
    scored = text.split("run_scored()", 1)[1].split("\nprepare_cluster()", 1)[0]
    assert scored.index('if sealed "$bundle"') < scored.index("rm -rf")
