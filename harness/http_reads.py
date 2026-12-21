"""Bounded, read-only catalog checks against the episode's configured frontend."""

import json
import re
import urllib.error
import urllib.request


def check_product(frontend_url: str, product_id: str = "") -> dict:
    if product_id and not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", product_id):
        raise ValueError("product_id must contain only letters, digits, underscores or hyphens (max 128)")
    path = "/api/products" + ("/" + product_id if product_id else "")

    # No arbitrary host, path, method or redirect supplied by the model.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(frontend_url.rstrip("/") + path + "?currencyCode=USD", timeout=10) as response:
            status, raw = response.status, response.read(65537)
    except urllib.error.HTTPError as exc:
        return {"path": path, "status": exc.code, "healthy": False}
    if len(raw) > 65536:
        return {"path": path, "status": status, "healthy": False, "error": "response exceeds 65536 bytes"}
    try:
        body = json.loads(raw)
    except ValueError:
        return {"path": path, "status": status, "healthy": False, "error": "response is not JSON"}
    if product_id:
        healthy = isinstance(body, dict) and body.get("id") == product_id and bool(body.get("name"))
    else:
        healthy = isinstance(body, list) and bool(body)
    return {"path": path, "status": status, "healthy": 200 <= status < 300 and healthy, "body": body}
