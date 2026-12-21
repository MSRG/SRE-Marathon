"""Astronomy Shop defaults both alert layers on, and a release's rule set must match exactly."""

import pytest

from envs.telemetry.deploy import (
    application_enabled,
    astronomy_alert_layers,
    enabled_rule_ids,
    infrastructure_enabled,
    pack_rule_ids,
)
from harness.episode import _check_rule_pack
from harness.errors import EpisodeError
from scoring.release import Release


@pytest.fixture(autouse=True)
def _clear_alert_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MARATHON_ALERT_INFRASTRUCTURE", raising=False)
    monkeypatch.delenv("MARATHON_ALERT_APPLICATION", raising=False)


def test_astronomy_defaults_both_layers_on():
    assert astronomy_alert_layers() == (True, True)
    assert infrastructure_enabled("otel-demo-2.2.0-chart-0.40.10") is True
    assert application_enabled("as") is True


def test_an_explicit_zero_turns_an_astronomy_layer_off(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MARATHON_ALERT_INFRASTRUCTURE", "0")
    monkeypatch.setenv("MARATHON_ALERT_APPLICATION", "false")
    assert astronomy_alert_layers() == (False, False)


def test_other_applications_leave_the_astronomy_layers_off():
    assert infrastructure_enabled() is False
    assert application_enabled("online-boutique") is False
    assert infrastructure_enabled("train-ticket") is False
    base = set(pack_rule_ids())
    assert set(enabled_rule_ids("online-boutique")) == base
    astronomy = set(enabled_rule_ids("as"))
    assert "ContainerCPUThrottlingHigh" in astronomy
    assert "RPCClientErrorRateHigh" in astronomy
    assert astronomy - base


def test_preflight_requires_the_release_rule_set_exactly():
    expected = tuple(f"rule-{index:02d}" for index in range(44))
    release = Release(release_id="r", rule_pack="pack", library="lib", app="app", rule_ids=expected)
    _check_rule_pack(release, set(expected))
    loaded = set(expected) | {f"extra-{index:02d}" for index in range(30)}
    assert len(loaded) == 74
    with pytest.raises(EpisodeError, match=r"missing \[\]; unexpected") as raised:
        _check_rule_pack(release, loaded)
    assert "extra-00" in str(raised.value)
    with pytest.raises(EpisodeError, match="missing"):
        _check_rule_pack(release, set(expected[1:]))
