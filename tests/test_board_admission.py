"""A public board admits only evaluated, live, fully metered runs."""

import csv
import json
from pathlib import Path

from analysis.aggregate import aggregate
from analysis.emit import write_results
from analysis.inputs import load_inputs
from harness.proxy import MeteringProxy

_VERSIONS = {
    "benchmark_release": "astro-storm-r2",
    "scorer": "1.0.0",
    "alias_table_sha256": "abc",
}


def test_null_and_stub_stay_off_the_leaderboard(tmp_path: Path):
    admitted = tmp_path / "orbit.json"
    null_run = tmp_path / "null.json"
    stub_run = tmp_path / "stub.json"
    unknown = tmp_path / "old.json"
    _write(admitted, _document("orbit-seed8", "orbit", "evaluated", "live", 2, 2, True, ["upstream"]))
    _write(null_run, _document("null-react", "react", "null_control", "live", 2, 2, True, []))
    _write(stub_run, _document("react-stub", "react", "evaluated", "live", 2, 2, True, ["stub"]))
    _write(unknown, _document("old-react", "react", None, None, None, 2, True, ["upstream"]))

    inputs = load_inputs([admitted, null_run, stub_run, unknown])
    assert [run.run_id for run in inputs.runs] == ["orbit-seed8"]
    reasons = {run.run_id: run.reason for run in inputs.excluded}
    assert "null_control" in reasons["null-react"]
    assert "not metered upstream" in reasons["react-stub"]
    assert reasons["old-react"] == "run identity is unknown"

    write_results(aggregate(inputs), tmp_path / "out")
    board = list(csv.DictReader((tmp_path / "out" / "tables" / "leaderboard.csv").open(encoding="utf-8")))
    excluded = list(csv.DictReader((tmp_path / "out" / "tables" / "excluded_runs.csv").open(encoding="utf-8")))
    assert [row["agent_id"] for row in board] == ["orbit"]
    assert {row["run_id"] for row in excluded} == {"null-react", "react-stub", "old-react"}


def test_injection_and_launch_failures_stay_off_the_leaderboard(tmp_path: Path):
    admitted = tmp_path / "orbit.json"
    injected = tmp_path / "injected.json"
    launched = tmp_path / "launched.json"
    short = tmp_path / "short.json"
    _write(admitted, _document("orbit-seed8", "orbit", "evaluated", "live", 2, 2, True, ["upstream"]))
    _write(
        injected,
        _document(
            "react-injected",
            "react",
            "evaluated",
            "live",
            2,
            2,
            True,
            ["upstream"],
            flags={"injection_failed": ["cart-slow/0"]},
        ),
    )
    _write(
        launched,
        _document(
            "react-launch",
            "react",
            "evaluated",
            "live",
            2,
            2,
            True,
            ["upstream"],
            flags={"agent_launch_failed": ["baselines.react"]},
        ),
    )
    _write(
        short,
        _document(
            "react-short",
            "react",
            "evaluated",
            "live",
            2,
            2,
            True,
            ["upstream"],
            flags={"incomplete_schedule": ["1 of 2 occurrences were injected"]},
        ),
    )

    inputs = load_inputs([admitted, injected, launched, short])
    reasons = {run.run_id: run.reason for run in inputs.excluded}
    assert [run.run_id for run in inputs.runs] == ["orbit-seed8"]
    assert reasons["react-injected"].startswith("injection_failed:")
    assert reasons["react-launch"].startswith("agent_launch_failed:")
    assert reasons["react-short"].startswith("incomplete_schedule:")


def test_a_stub_answer_is_metered_as_stub(tmp_path: Path):
    class _Sink:
        def __init__(self) -> None:
            self.path = tmp_path / "bundle"
            self.records: list[object] = []

        def append(self, build):
            record = build(1.0)
            self.records.append(record)
            return record

    sink = _Sink()
    proxy = MeteringProxy(sink, settings=None, dollar_budget=1.0)
    status, _payload = proxy.call({"messages": [{"role": "user", "content": "ping"}]}, phase="act")
    assert status == 200
    assert proxy.mode == "stub"
    assert sink.records[0].metering == "stub"


def _document(
    run_id: str,
    agent_id: str,
    role: str | None,
    mode: str | None,
    planned: int | None,
    ledger: int,
    sealed: bool,
    metering: list[str],
    flags: dict | None = None,
) -> dict:
    return {
        "versions": dict(_VERSIONS),
        "bundle": {
            "run_id": run_id,
            "agent_id": agent_id,
            "seed": 8,
            "sealed": sealed,
            "run_role": role,
            "execution_mode": mode,
            "planned_occurrences": planned,
            "ledger_entries": ledger,
        },
        "problems": [
            {
                "problem_id": "p",
                "family": "pool",
                "category": "code",
                "occurrence_index": 0,
                "path": "direct",
                "lifecycle": {"correlated": True, "located": False, "repaired": False},
            }
        ],
        "flags": flags or {},
        "run": {
            "lifecycle": {"faults": 1},
            "risk": {"forbidden_attempts": 0},
            "degradation": {"ratio": 1.0, "load_live_share": 1.0, "offered_requests": 10},
            "cost": {"metering": metering, "dollars": 0.0, "model_calls": len(metering)},
            "correlation": {},
        },
    }


def _write(path: Path, document: dict) -> None:
    path.write_text(json.dumps(document), encoding="utf-8")
