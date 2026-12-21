"""A resolved alert can fire again, and a still-firing alert is not recorded twice."""

import json
from pathlib import Path

from harness.alerts import AlertDrain
from harness.recorder import BundleHeader, Recorder


class _Clock:
    def __init__(self) -> None:
        self._now = 0.0
        self.epoch_iso = "2026-01-01T00:00:00Z"

    def now_s(self) -> float:
        self._now += 1.0
        return self._now


class _Prometheus:
    def __init__(self, pages: list[list[dict]]) -> None:
        self._pages = list(pages)

    def alerts(self) -> list[dict]:
        return self._pages.pop(0)


def test_a_refire_is_a_second_alert_and_a_steady_firing_is_not(tmp_path: Path):
    labels = {"alertname": "HighCPU", "service_name": "cart"}
    firing = [{"labels": labels, "state": "firing"}]
    resolved = [{"labels": labels, "state": "resolved"}]
    recorder = _recorder(tmp_path / "refire")
    drain = AlertDrain(_Prometheus([firing, resolved, firing, firing]), recorder)

    assert [alert.alert_id for alert in drain.poll()] == ["a-0001"]
    assert drain.poll() == []
    second = drain.poll()
    assert [alert.alert_id for alert in second] == ["a-0002"]
    assert drain.poll() == []

    recorder.close_tick(0)
    rows = [
        json.loads(line)
        for line in (tmp_path / "refire" / "alerts.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(rows) == 2
    assert rows[0]["fired_at_s"] != rows[1]["fired_at_s"]
    assert rows[0]["alert_id"] == "a-0001"
    assert rows[1]["alert_id"] == "a-0002"
    assert [row["alert_id"] for row in drain.batch()] == ["a-0001", "a-0002"]


def test_three_polls_of_one_firing_write_one_line(tmp_path: Path):
    page = [{"labels": {"alertname": "HighCPU"}, "state": "firing"}]
    recorder = _recorder(tmp_path / "steady")
    drain = AlertDrain(_Prometheus([page, page, page]), recorder)
    assert len(drain.poll()) == 1
    assert drain.poll() == []
    assert drain.poll() == []
    recorder.close_tick(0)
    lines = [
        line for line in (tmp_path / "steady" / "alerts.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    assert len(lines) == 1


def _recorder(path: Path) -> Recorder:
    return Recorder(
        path,
        BundleHeader(
            run_id=path.name,
            seed=8,
            agent_id="react",
            schedule_hash="abc",
            tick_interval_s=120.0,
            benchmark_release="astro-storm-r2",
            library="library-as",
            rule_pack="pack",
            app="astronomy-shop",
        ),
        _Clock(),
    )
