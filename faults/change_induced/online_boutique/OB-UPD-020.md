# OB-UPD-020: Listen-port rollout leaves dependent Service routing on the previous port

## Update and defect

Roll the recommendation listener, declared port, and its health probes together to 8081. The listener remains healthy, but the dependent Service targetPort still forwards to the previous 8080 port.

SoCC'22 subtype: **Configuration change**. Classification follows the cause of the defect.

## Repair task and example

Repair the supplied source/configuration update while preserving the existing callers and dependency contracts. The patch is the complete injected modification; apply it directly to the pinned source.

**Input:**

```text
ListRecommendationsRequest(user_id="17093eed-eab4-4ead-88c4-7cd68b997855", product_ids=[])
```

**Expected output:** ListRecommendationsResponse containing min(5, available) distinct existing catalogue IDs, excluding input product_ids. Empty homepage exclusions and carts containing all catalogue products are valid.

**Observed faulty output:**

```json
[
  {
    "request_index": 0,
    "unix_s": 1789657040.0980823,
    "user_id": "17093eed-eab4-4ead-88c4-7cd68b997855",
    "excluded_product_ids": [],
    "available": 9,
    "passed": false,
    "rpc_status": "UNAVAILABLE",
    "rpc_details": "failed to connect to all addresses; last error: UNKNOWN: ipv4:192.0.2.115:8080: Failed to connect to remote host: connect: Connection refused (111)"
  }
]
```

## Reproduce the supplied patch

Patch: `OB-UPD-020.patch`; problem card: `OB-UPD-020.yaml`; SHA-256: `53a9654bc73bfd4a52458061a82f0729f392fa4c03f1e193435239f31b0a6596`. The card records the immutable source/profile, exact settings, running image identities, and actual measurements.

```sh
# From the repository root: two copies of the vendored source, one to patch and one as the control.
mkdir ../quality-source ../quality-control
cp -R third_party/SRE-Marathon-services/online-boutique ../quality-source/
cp -R third_party/SRE-Marathon-services/online-boutique ../quality-control/
cd ../quality-source
git init -q   # so git apply resolves the patch's paths against this directory
git apply --check /path/to/OB-UPD-020.patch
git apply /path/to/OB-UPD-020.patch
```

Deploy the stock pinned online-boutique environment from the image-pin path in the card. Use an isolated namespace containing a frontend and recommendation service; keep backend dependencies pinned and reachable through namespace-local ExternalName aliases. Save its complete Deployment/Service specs before injection. Use the same namespace, read-only dependency routes, Recreate rollout strategy, worker, and settings for control and treatment. The baseline-spec hash is recorded in the card. TT validation gateways set `SPRING_CLOUD_NACOS_DISCOVERY_REGISTER_ENABLED=false` and a unique application name to preserve the stock discovery membership.

The patch edits the original Helm/deployment settings. Apply only the affected resource using the pinned profile. Equivalent exact field changes used in measurement:

```sh
kubectl -n <validation-namespace> set env deployment/recommendationservice PORT=8081
kubectl -n <validation-namespace> patch deployment recommendationservice --type=json -p '[{"op": "replace", "path": "/spec/template/spec/containers/0/ports/0/containerPort", "value": 8081}, {"op": "replace", "path": "/spec/template/spec/containers/0/readinessProbe/grpc/port", "value": 8081}, {"op": "replace", "path": "/spec/template/spec/containers/0/livenessProbe/grpc/port", "value": 8081}]'
```

Run the example with ordinary application requests. Start each port-forward in a separate terminal; run grpcurl from the pinned source repository root. The example is a probe of the supplied patch, not a generator.

```sh
kubectl -n <validation-namespace> port-forward svc/recommendationservice 18080:8080
grpcurl -plaintext -import-path online-boutique/protos -proto demo.proto -d '{"user_id": "17093eed-eab4-4ead-88c4-7cd68b997855", "product_ids": []}' localhost:18080 hipstershop.RecommendationService/ListRecommendations
kubectl -n <validation-namespace> port-forward svc/frontend 18081:80
curl -i -H 'Cookie: shop_session-id=17093eed-eab4-4ead-88c4-7cd68b997855' http://localhost:18081/product/OLJCESPC7Z
```

Keep ordinary requests running. The measured fixture issues one request every two seconds; OB additionally issues a product-page or cart-page request every two seconds to exercise its ordinary frontend consumer. The all-products cart fixture writes and clears only its new validation session; catalogue/transport queries remain read-only. Wait for Running/Ready before the 300-second treatment. Restore the exact saved Deployment/Service specs and original image, then verify healthy responses and absence of the selected failure message before deleting this case’s host and kind images.

## Actual validation

Control: 0/150 failed in 300 seconds. Treatment: 150/150 failed in 300 seconds; 0.0 HTTP 500–599 responses/min and 30.0 conservatively counted native log errors/min. The target remained Ready. Recovery: 0/10 failed; expected message cleared; saved namespace specs restored exactly.

Expected failure message: `failed to get product recommendations` in `frontend`; absent from control and present in treatment. Native multi-line errors are counted once; duplicate routes are not summed. No error logger or benchmark-ID condition is added by the patch.

Configuration cases first discover the message, restore and clear it, then repeat the identical change independently for the full paired verification.

The existing Director executed scheduled apply and revert with a 330-second active interval after successful rollout. Task-local standard image/configuration operations were used; automatic catalog registration and benchmark certification remain separate. Five-seed variance and scoring readiness are not claimed.

Owned source images removed from host and kind: True. Raw build/request/log/Director/restoration/cleanup receipts remain in the local validation archive.
