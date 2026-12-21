"""r2 pins a fix line from each code patch, and the seed8 schedule probes UPD-75 at quantity 2."""

import re
from pathlib import Path

from harness.config import load_episode_config
from scoring.metrics.repair import _artifact_verifiable
from scoring.release import load_release

_ROOT = Path(__file__).resolve().parents[1]
_PATCH_ROOTS = {
    "astro": _ROOT / "faults/change_induced/astronomy_shop",
    "ob": _ROOT / "faults/change_induced/online_boutique",
    "tt": _ROOT / "faults/change_induced/train_ticket",
}
_UPD75 = "patch-upd-75-cart-bundle-duplicate-key"


def test_r2_code_problems_carry_a_line_from_their_patch():
    for name in ("astro-storm-r2", "ob-storm-r2", "tt-storm-r2"):
        release = load_release(_ROOT / "releases" / name)
        assert release.release_id == name
        code = [problem for problem in release.problems.values() if problem.artifact.kind == "code"]
        assert code
        for problem in code:
            assert problem.artifact.golden_hunks
            assert problem.artifact.baseline_image_digests == {}
            patch = _patch_for(problem.problem_id).read_text(encoding="utf-8")
            assert all(hunk in patch for hunk in problem.artifact.golden_hunks)

    upd75 = load_release(_ROOT / "releases/astro-storm-r2").certification(_UPD75)
    assert upd75 is not None
    assert _artifact_verifiable(upd75) is True


def test_seed8_schedule_uses_r2_and_probes_upd75_at_quantity_2():
    config = load_episode_config(_ROOT / "harness/configs/eval/storm-astro-seed8.yaml")
    assert config.release_id == "astro-storm-r2"
    assert config.run_id == "storm-astro-seed8"
    assert _quantities(config)[_UPD75] == [2]


def _quantities(config) -> dict[str, list[int]]:
    found: dict[str, list[int]] = {}
    for problem in config.problems:
        for step in problem.spec.probe.steps:
            item = (step.body or {}).get("item") if isinstance(step.body, dict) else None
            if isinstance(item, dict) and "quantity" in item:
                found.setdefault(problem.spec.problem_id, []).append(item["quantity"])
    return found


def _patch_for(problem_id: str) -> Path:
    patterns = (
        (r"patch-ob-upd-(\d+)", "ob", "OB-UPD-{0}.patch"),
        (r"patch-tt-upd-(\d+)", "tt", "TT-UPD-{0}.patch"),
        (r"patch-upd-(\d+)", "astro", "UPD-{0}.patch"),
    )
    for pattern, app, fmt in patterns:
        match = re.search(pattern, problem_id)
        if match:
            return _PATCH_ROOTS[app] / fmt.format(match.group(1))
    raise AssertionError(problem_id)
