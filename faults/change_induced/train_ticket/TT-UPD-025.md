# TT-UPD-025: Discovery-namespace reader and deployment writer use different keys

## Update and defect

Make the discovery namespace configurable in the gateway and deployment. The deployment writes NACOS_DISCOVERY_NAMESPACE=public while the reader expects NACOS_NAMESPACE_ID and selects its ticket-canary fallback.

SoCC'22 subtype: **Configuration sync**. Classification follows the cause of the defect.

## Repair task and example

Repair the supplied source/configuration update while preserving the existing callers and dependency contracts. The patch is the complete injected modification; apply it directly to the pinned source.

**Input:**

```text
GET /api/v1/travelservice/trips; Accept: */*
```

**Expected output:** HTTP 200 with JSON status=1 and the nonempty list/search data or login token returned by the unmodified control.

**Observed faulty output:**

```json
[
  {
    "unix_s": 1789660431.6927822,
    "path": "/api/v1/travelservice/trips",
    "method": "GET",
    "request_body": null,
    "accept": "*/*",
    "passed": false,
    "http_status": 503,
    "response_text": "{\"timestamp\":\"2026-09-17T15:53:52.660+00:00\",\"path\":\"/api/v1/travelservice/trips\",\"status\":503,\"error\":\"Service Unavailable\",\"message\":\"\",\"requestId\":\"2f4e04d7\"}"
  }
]
```

## Reproduce the supplied patch

Patch: `TT-UPD-025.patch`; problem card: `TT-UPD-025.yaml`; SHA-256: `ad8b9a5eae64c09f0126595cb16308a54e0fb76f403b4048554df1821cd20527`. The card records the immutable source/profile, exact settings, running image identities, and actual measurements.

```sh
# From the repository root: two copies of the vendored source, one to patch and one as the control.
# This record names a8bcd2af…; the vendored ef3aa8d7… is a merge commit with the identical tree.
mkdir ../quality-source ../quality-control
cp -R third_party/SRE-Marathon-services/train-ticket ../quality-source/
cp -R third_party/SRE-Marathon-services/train-ticket ../quality-control/
cd ../quality-source
git init -q   # so git apply resolves the patch's paths against this directory
git apply --check /path/to/TT-UPD-025.patch
git apply /path/to/TT-UPD-025.patch
```

Deploy the stock pinned train-ticket environment from the image-pin path in the card. Use an isolated namespace containing the gateway and ts-ui-dashboard Nginx proxy; keep backend dependencies pinned and reachable through namespace-local ExternalName aliases. Save its complete Deployment/Service specs before injection. Use the same namespace, read-only dependency routes, Recreate rollout strategy, worker, and settings for control and treatment. The baseline-spec hash is recorded in the card. TT validation gateways set `SPRING_CLOUD_NACOS_DISCOVERY_REGISTER_ENABLED=false` and a unique application name to preserve the stock discovery membership.

Package the gateway using the existing Maven reactor and JDK 8, with tests enabled. Run the same recipe in `../quality-control` for the control image.

```sh
cd train-ticket
docker run --rm -v "$PWD:/work" -v "$PWD/quality-maven-cache:/root/.m2/repository" -w /work maven:3.9.9-eclipse-temurin-8 mvn -B -pl ts-gateway-service -am package
cd ts-gateway-service
cat > /tmp/quality-gateway.Dockerfile <<'EOF'
FROM codewisdom/ts-gateway-service@sha256:a2e6064b042c0d5fe2cf10452e8385b56ccb02210b9ff0cb840c2497894c72bb
COPY target/ts-gateway-service-1.0.jar /app/ts-gateway-service-1.0.jar
CMD ["java", "-Xmx200m", "-jar", "/app/ts-gateway-service-1.0.jar"]
EOF
docker build -f /tmp/quality-gateway.Dockerfile -t quality/tt-upd-025:fault .
kind load docker-image --name mirage quality/tt-upd-025:fault
```

After a 300-second healthy control, inject the built patched image:

```sh
kubectl -n <validation-namespace> set image deployment/ts-gateway-service ts-gateway-service=quality/tt-upd-025:fault
```

The patch edits the original Helm/deployment settings. Apply only the affected resource using the pinned profile. Equivalent exact field changes used in measurement:

```sh
kubectl -n <validation-namespace> set env deployment/ts-gateway-service NACOS_DISCOVERY_NAMESPACE=public
```

Run the example with ordinary application requests. Start each port-forward in a separate terminal; run grpcurl from the pinned source repository root. The example is a probe of the supplied patch, not a generator.

```sh
kubectl -n <validation-namespace> port-forward svc/ts-ui-dashboard 18081:8080
curl -i -X GET -H 'Accept: */*' http://localhost:18081/api/v1/travelservice/trips
```

Keep ordinary requests running. The measured fixture issues one request every two seconds; OB additionally issues a product-page or cart-page request every two seconds to exercise its ordinary frontend consumer. The all-products cart fixture writes and clears only its new validation session; catalogue/transport queries remain read-only. Wait for Running/Ready before the 300-second treatment. Restore the exact saved Deployment/Service specs and original image, then verify healthy responses and absence of the selected failure message before deleting this case’s host and kind images.

## Actual validation

Control: 0/150 failed in 300 seconds. Treatment: 150/150 failed in 300 seconds; 30.0 HTTP 500–599 responses/min and 0.0 conservatively counted native log errors/min. The target remained Ready. Recovery: 0/10 failed; expected message cleared; saved namespace specs restored exactly.

Expected failure message: `Service Unavailable` in `ts-gateway-service`; absent from control and present in treatment. Native multi-line errors are counted once; duplicate routes are not summed. No error logger or benchmark-ID condition is added by the patch.

Configuration cases first discover the message, restore and clear it, then repeat the identical change independently for the full paired verification.

The existing Director executed scheduled apply and revert with a 330-second active interval after successful rollout. Task-local standard image/configuration operations were used; automatic catalog registration and benchmark certification remain separate. Five-seed variance and scoring readiness are not claimed.

Owned source images removed from host and kind: True. Raw build/request/log/Director/restoration/cleanup receipts remain in the local validation archive.
