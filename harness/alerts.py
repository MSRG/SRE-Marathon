"""Collect Prometheus alerts and deliver each batch to the agent."""

import logging
import threading
import time

from harness.prom import Prometheus
from harness.recorder import Recorder
from scoring.records import Alert

logger = logging.getLogger("marathon.harness.alerts")

AGENT_RULE_PREFIX = "agent/"
"""Agents may author rules only in this namespace, and those alerts are left out of correlation scoring."""

_AlertKey = tuple[str, tuple[tuple[str, str], ...]]


class AlertDrain:
    """Polls one Prometheus and records each firing interval once.

    ``_seen`` is the interval that is firing now and has already been written. A state other than
    ``firing`` ends that interval, so the next firing of the same labels is a new alert.
    """

    def __init__(self, prometheus: Prometheus, recorder: Recorder) -> None:
        self._prometheus = prometheus
        self._recorder = recorder
        self._seen: set[_AlertKey] = set()
        self._recorded: list[Alert] = []
        self._observation: tuple[dict, float] | None = None
        self._next_id = 0
        self._lock = threading.Lock()

    def poll(self) -> list[Alert]:
        """Record each alert that entered firing since the last poll, and return just those."""
        fresh = []
        observed = self._prometheus.alerts()
        states = {}
        with self._lock:
            for raw in observed:
                labels = {str(key): str(value) for key, value in (raw.get("labels") or {}).items()}
                key = (labels.get("alertname", ""), tuple(sorted(labels.items())))
                states[key] = raw.get("state", "unknown")
                if raw.get("state") != "firing":
                    self._seen.discard(key)
                    continue
                rule_id = labels.get("alertname", "")
                if not rule_id:
                    logger.warning("skipping an alert with no alertname label: %r", raw)
                    continue
                if key in self._seen:
                    continue
                self._seen.add(key)
                self._next_id += 1
                alert_id = f"a-{self._next_id:04d}"
                alert = self._recorder.append(
                    lambda ts, alert_id=alert_id, rule_id=rule_id, labels=labels: Alert(
                        alert_id=alert_id,
                        rule_id=rule_id,
                        labels=labels,
                        fired_at_s=ts,
                        source="agent" if rule_id.startswith(AGENT_RULE_PREFIX) else "pack",
                    )
                )
                self._recorded.append(alert)
                fresh.append(alert)
                logger.info("alert %s fired: %s %s", alert.alert_id, alert.rule_id, alert.labels)
            self._observation = (states, time.time())
        return fresh

    def batch(self) -> list[dict]:
        """What the agent is shown: every alert recorded so far this run."""
        with self._lock:
            states, observed_at = self._observation if self._observation is not None else ({}, None)
            recorded = list(self._recorded)
        return [
            {
                "alert_id": alert.alert_id,
                "rule_id": alert.rule_id,
                "labels": dict(alert.labels),
                "fired_at_s": alert.fired_at_s,
                "current_state": states.get((alert.rule_id, tuple(sorted(alert.labels.items()))), "not_firing")
                if observed_at is not None
                else "unknown",
                "observed_at_unix": observed_at,
            }
            for alert in recorded
        ]
