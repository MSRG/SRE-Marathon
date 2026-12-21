"""Evaluate fault symptoms with HTTP request sequences."""

import http.client
import json
import logging
import urllib.error
import urllib.parse
import urllib.request

from harness.config import ProbeSpec, ProbeStep

logger = logging.getLogger("marathon.harness.probes")

TIMEOUT_S = 10.0


def check(frontend_url: str, spec: ProbeSpec) -> tuple[str, str]:
    """Run the probe once."""
    base = frontend_url.rstrip("/")
    for step in spec.steps[:-1]:
        verdict, evidence = _request(base, step)
        if verdict != "green":
            logger.warning("probe %s could not be set up: %s", spec.probe_id, evidence)
            return "error", f"setup {evidence}"
    return _request(base, spec.steps[-1])


def _request(base: str, step: ProbeStep) -> tuple[str, str]:
    """One step of a probe, as a verdict and the evidence line the bundle records."""
    url = base + step.path
    if step.query:
        url += "?" + urllib.parse.urlencode(step.query)
    data, headers = _encoded_body(step)
    request = urllib.request.Request(url, data=data, headers=headers, method=step.method)
    label = f"{step.method} {step.path}"
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            status = response.status
            body = response.read()
    except urllib.error.HTTPError as exc:
        return "red", f"{label} -> {exc.code}"
    except (OSError, http.client.HTTPException) as exc:
        # URLError and a timeout are OSErrors; a connection the server drops mid-response (RemoteDisconnected) is an HTTPException.
        return "error", f"{label} -> unreachable: {exc}"

    if not 200 <= status < 300:
        return "red", f"{label} -> {status}"
    if not _nonempty_payload(body):
        return "red", f"{label} -> {status} but empty"
    return "green", f"{label} -> {status}"


def _encoded_body(step: ProbeStep) -> tuple[bytes | None, dict[str, str]]:
    """The request body and its content type: a form for the HTML storefronts, JSON otherwise."""
    if step.form is not None:
        return urllib.parse.urlencode(step.form).encode("utf-8"), {"Content-Type": "application/x-www-form-urlencoded"}
    if step.body is not None:
        return json.dumps(step.body).encode("utf-8"), {"Content-Type": "application/json"}
    return None, {}


def _nonempty_payload(body: bytes) -> bool:
    """A collection endpoint answers 2xx with an empty list when its backend is gone."""
    try:
        payload = json.loads(body)
    except ValueError:
        return bool(body.strip())
    if isinstance(payload, dict):
        for key in ("products", "items", "data"):
            if key in payload:
                return bool(payload[key])
    return bool(payload)
