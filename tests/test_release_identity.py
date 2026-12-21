"""A release digest, a workload fingerprint, and a seal that cannot leave the bundle."""

import hashlib
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from harness.config import load_episode_config, workload_fingerprint
from harness.render_release import main
from scoring.bundle import load_bundle, seal_for
from scoring.errors import SealError
from scoring.records import LlmCall
from scoring.release import load_release, release_sha256
from scripts.check_reference_bundle import reference_identity_failures

ROOT = Path(__file__).resolve().parents[1]
_SAMPLE = ROOT / "harness" / "configs" / "eval" / "single-injection-sample.yaml"


def test_release_digest_covers_the_files_in_order(tmp_path: Path):
    release = tmp_path / "rel"
    release.mkdir()
    (release / "release.json").write_text(
        json.dumps({"release_id": "r", "rule_pack": "p", "library": "l", "app": "a"}) + "\n",
        encoding="utf-8",
    )
    (release / "rules.json").write_text("[]\n", encoding="utf-8")
    (release / "aliases.json").write_text('{"artifact_aliases": [], "category_aliases": []}\n', encoding="utf-8")
    absent = release_sha256(release)
    routes = release / "routes.json"
    routes.write_bytes(b"")
    assert release_sha256(release) == absent
    routes.unlink()
    assert not routes.exists()
    problems = release / "problems"
    problems.mkdir()
    (problems / "p.json").write_text('{"problem_id": "p", "artifact": {"kind": "chaos_cleared"}}\n', encoding="utf-8")
    changed = release_sha256(release)
    assert changed != absent
    loaded = load_release(release)
    assert loaded.release_sha256 == changed


def test_run_id_and_agent_id_do_not_change_the_workload_fingerprint():
    shared = {"seed": 8, "problems": [{"problem_id": "p"}]}
    left = workload_fingerprint({"run_id": "one", "agent_id": "react", **shared})
    right = workload_fingerprint({"agent_id": "orbit", "run_id": "two", **shared})
    other = workload_fingerprint({"run_id": "one", "agent_id": "react", "seed": 7, "problems": shared["problems"]})
    assert left == right
    assert left != other


def test_nan_token_counts_are_refused():
    payload = json.loads('{"ts_s": 1.0, "tokens_in": NaN, "tokens_out": 1, "dollars": null}')
    with pytest.raises(ValidationError):
        LlmCall.model_validate(payload)
    with pytest.raises(ValidationError):
        LlmCall.model_validate({"ts_s": 1.0, "tokens_in": 1, "tokens_out": 1, "dollars": float("nan")})


def test_a_seal_path_cannot_leave_the_bundle(tmp_path: Path):
    bundle = _bundle(tmp_path / "run", seed=8)
    manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
    manifest["seal"]["..%2f"] = "abc"
    (bundle / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(SealError, match="escapes"):
        load_bundle(bundle)

    manifest["seal"].pop("..%2f")
    manifest["seal"]["/etc/passwd"] = "abc"
    (bundle / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(SealError, match="escapes"):
        load_bundle(bundle)


def test_an_unsealed_bundle_is_not_a_public_score(tmp_path: Path):
    bundle = _bundle(tmp_path / "run", seed=8, sealed=False)
    with pytest.raises(SealError, match="not sealed"):
        load_bundle(bundle)


def test_refs_from_a_different_seed_does_not_change_refs(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    config_path = tmp_path / "episode.yaml"
    config_path.write_text(_SAMPLE.read_text(encoding="utf-8").replace("seed: 7\n", "seed: 8\n", 1), encoding="utf-8")
    bundle = _bundle(tmp_path / "null-seed7", seed=7)
    release = tmp_path / "release"
    release.mkdir()
    refs = release / "refs.json"
    original = '{"8": {"null": 1.0, "oracle": 0.0}}\n'
    refs.write_text(original, encoding="utf-8")

    code = main(["--config", str(config_path), "--release-dir", str(release), "--refs-from", str(bundle)])
    captured = capsys.readouterr()
    assert code == 1
    assert "seed 7" in captured.err
    assert refs.read_text(encoding="utf-8") == original
    assert hashlib.sha256(refs.read_bytes()).hexdigest() == hashlib.sha256(original.encode()).hexdigest()


def test_a_matching_null_bundle_is_the_same_workload(tmp_path: Path):
    config = load_episode_config(_SAMPLE)
    bundle = _bundle(
        tmp_path / "sample-null",
        seed=config.seed,
        fingerprint=config.workload_fingerprint,
        ledger=_ledger_line(),
    )
    assert reference_identity_failures(bundle, config) == []

    shifted = _bundle(tmp_path / "other", seed=config.seed, role="evaluated", fingerprint=config.workload_fingerprint)
    assert any("null_control" in failure for failure in reference_identity_failures(shifted, config))


def test_a_bundle_without_a_fingerprint_matches_problem_ids(tmp_path: Path):
    config = load_episode_config(_SAMPLE)
    bundle = _bundle(tmp_path / "old-null", seed=config.seed, role=None, ledger=_ledger_line())
    assert reference_identity_failures(bundle, config) == []

    touched = _bundle(tmp_path / "agent-run", seed=config.seed, role=None, events=_event_line())
    reasons = reference_identity_failures(touched, config)
    assert any("agentless" in reason for reason in reasons)
    assert any("problem ids" in reason for reason in reasons)


def _ledger_line() -> str:
    return json.dumps(
        {
            "problem_id": "dependency-currency-slow-dependency",
            "occurrence_index": 0,
            "category": "dependency",
            "family": "slow-dependency",
            "path": "direct",
            "t0_s": 0.0,
            "services": ["currency"],
            "culprit_ref": "deployment/currency:netem-delay",
            "cone": ["currency"],
            "symptom_oracle_id": "probe-currency",
            "artifact_oracle_id": "chaos-cleared",
            "namespace": "astronomy-shop-a",
        }
    )


def _event_line() -> str:
    return json.dumps({"ts_s": 1.0, "kind": "agent_turn_failed", "target": "turn"})


def _bundle(
    path: Path,
    *,
    seed: int,
    sealed: bool = True,
    role: str | None = "null_control",
    fingerprint: str | None = None,
    ledger: str = "",
    events: str = "",
) -> Path:
    path.mkdir()
    names = ("ledger.jsonl", "alerts.jsonl", "probes.jsonl", "events.jsonl", "audit.jsonl", "llm.jsonl", "claims.jsonl")
    for name in names:
        (path / name).write_text("", encoding="utf-8")
    if ledger:
        (path / "ledger.jsonl").write_text(ledger + "\n", encoding="utf-8")
    if events:
        (path / "events.jsonl").write_text(events + "\n", encoding="utf-8")
    (path / "snapshots").mkdir()
    (path / "series").mkdir()
    manifest = {
        "run_id": path.name,
        "seed": seed,
        "agent_id": "react",
        "run_role": role,
        "execution_mode": "live",
        "planned_occurrences": 1,
        "clock_epoch": "2026-01-01T00:00:00+00:00",
        "schedule_hash": "abc",
        "workload_fingerprint": fingerprint,
        "versions": {
            "benchmark_release": "r",
            "bundle_schema": "1",
            "library": "lib",
            "rule_pack": "pack",
            "app": "app",
        },
        "tick_interval_s": 120.0,
        "horizon_s": 120.0,
        "seal": seal_for(path),
        "sealed": sealed,
    }
    (path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return path
