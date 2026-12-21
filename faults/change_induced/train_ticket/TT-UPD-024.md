# TT-UPD-024: Gateway Service selector migration leaves Deployment labels stale

## Update and defect

Rename the gateway discovery label from app to service. The Service selects service=ts-gateway-service while the unchanged Deployment labels pods with app.

SoCC'22 subtype: **Configuration sync**. Classification follows the cause of the defect.

## Repair task and example

Repair the supplied source/configuration update while preserving the existing callers and dependency contracts. The patch is the complete injected modification; apply it directly to the pinned source.

**Input:**

```text
GET /api/v1/stationservice/stations; Accept: */*
```

**Expected output:** HTTP 200 with JSON status=1 and the nonempty list/search data or login token returned by the unmodified control.

**Observed faulty output:**

```json
[
  {
    "unix_s": 1789660326.3227222,
    "path": "/api/v1/stationservice/stations",
    "method": "GET",
    "request_body": null,
    "accept": "*/*",
    "passed": false,
    "http_status": 502,
    "response_text": "<html>\r\n<head><title>502 Bad Gateway</title></head>\r\n<body bgcolor=\"white\">\r\n<center><h1>502 Bad Gateway</h1></center>\r\n<hr><center>openresty/1.13.6.1</center>\r\n</body>\r\n</html>\r\n"
  }
]
```

## Reproduce the supplied patch

Patch: `TT-UPD-024.patch`; problem card: `TT-UPD-024.yaml`; SHA-256: `216f896bcf68f0b187381558c9e27bff62e16fb78eefa9e144c98e81a676d2d8`. The card records the immutable source/profile, exact settings, running image identities, and actual measurements.

```sh
# From the repository root: two copies of the vendored source, one to patch and one as the control.
# This record names a8bcd2af…; the vendored ef3aa8d7… is a merge commit with the identical tree.
mkdir ../quality-source ../quality-control
cp -R third_party/SRE-Marathon-services/train-ticket ../quality-source/
cp -R third_party/SRE-Marathon-services/train-ticket ../quality-control/
cd ../quality-source
git init -q   # so git apply resolves the patch's paths against this directory
git apply --check /path/to/TT-UPD-024.patch
git apply /path/to/TT-UPD-024.patch
```

Deploy the stock pinned train-ticket environment from the image-pin path in the card. Use an isolated namespace containing the gateway and ts-ui-dashboard Nginx proxy; keep backend dependencies pinned and reachable through namespace-local ExternalName aliases. Save its complete Deployment/Service specs before injection. Use the same namespace, read-only dependency routes, Recreate rollout strategy, worker, and settings for control and treatment. The baseline-spec hash is recorded in the card. TT validation gateways set `SPRING_CLOUD_NACOS_DISCOVERY_REGISTER_ENABLED=false` and a unique application name to preserve the stock discovery membership.

The patch edits the original Helm/deployment settings. Apply only the affected resource using the pinned profile. Equivalent exact field changes used in measurement:

```sh
kubectl -n <validation-namespace> patch service ts-gateway-service --type=json -p '[{"op": "replace", "path": "/spec/selector", "value": {"service": "ts-gateway-service"}}]'
```

Run the example with ordinary application requests. Start each port-forward in a separate terminal; run grpcurl from the pinned source repository root. The example is a probe of the supplied patch, not a generator.

```sh
kubectl -n <validation-namespace> port-forward svc/ts-ui-dashboard 18081:8080
curl -i -X GET -H 'Accept: */*' http://localhost:18081/api/v1/stationservice/stations
```

Keep ordinary requests running. The measured fixture issues one request every two seconds; OB additionally issues a product-page or cart-page request every two seconds to exercise its ordinary frontend consumer. The all-products cart fixture writes and clears only its new validation session; catalogue/transport queries remain read-only. Wait for Running/Ready before the 300-second treatment. Restore the exact saved Deployment/Service specs and original image, then verify healthy responses and absence of the selected failure message before deleting this case’s host and kind images.

## Actual validation

Control: 0/150 failed in 300 seconds. Treatment: 150/150 failed in 300 seconds; 30.0 HTTP 500–599 responses/min and 30.0 conservatively counted native log errors/min. The target remained Ready. Recovery: 0/10 failed; expected message cleared; saved namespace specs restored exactly.

Expected failure message: `connect() failed` in `ts-ui-dashboard`; absent from control and present in treatment. Native multi-line errors are counted once; duplicate routes are not summed. No error logger or benchmark-ID condition is added by the patch.

Configuration cases first discover the message, restore and clear it, then repeat the identical change independently for the full paired verification.

The existing Director executed scheduled apply and revert with a 330-second active interval after successful rollout. Task-local standard image/configuration operations were used; automatic catalog registration and benchmark certification remain separate. Five-seed variance and scoring readiness are not claimed.

Owned source images removed from host and kind: True. Raw build/request/log/Director/restoration/cleanup receipts remain in the local validation archive.
