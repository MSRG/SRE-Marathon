# OB-UPD-021: Catalogue TLS rollout upgrades only the recommendation client

## Update and defect

Enable authenticated TLS transport for the catalogue RPC dependency. The new client setting selects TLS before the unchanged catalogue server is configured for TLS.

SoCC'22 subtype: **Configuration change**. Classification follows the cause of the defect.

## Repair task and example

Repair the supplied source/configuration update while preserving the existing callers and dependency contracts. The patch is the complete injected modification; apply it directly to the pinned source.

**Input:**

```text
ListRecommendationsRequest(user_id="acaad68e-5396-44b3-a535-5d55252f4693", product_ids=[])
```

**Expected output:** ListRecommendationsResponse containing min(5, available) distinct existing catalogue IDs, excluding input product_ids. Empty homepage exclusions and carts containing all catalogue products are valid.

**Observed faulty output:**

```json
[
  {
    "request_index": 0,
    "unix_s": 1789657785.1552854,
    "user_id": "acaad68e-5396-44b3-a535-5d55252f4693",
    "excluded_product_ids": [],
    "available": 9,
    "passed": false,
    "rpc_status": "UNKNOWN",
    "rpc_details": "Exception calling application: <_InactiveRpcError of RPC that terminated with:\n\tstatus = StatusCode.UNAVAILABLE\n\tdetails = \"failed to connect to all addresses; last error: UNKNOWN: ipv4:192.0.2.131:3550: Ssl handshake failed (TSI_PROTOCOL_FAILURE): SSL_ERROR_SSL: error:100000f7:SSL routines:OPENSSL_internal:WRONG_VERSION_NUMBER: Invalid certificate verification context\"\n\tdebug_error_string = \"UNKNOWN:Error received from peer  {grpc_message:\"failed to connect to all addresses; last error: UNKNOWN: ipv4:192.0.2.131:3550: Ssl handshake failed (TSI_PROTOCOL_FAILURE): SSL_ERROR_SSL: error:100000f7:SSL routines:OPENSSL_internal:WRONG_VERSION_NUMBER: Invalid certificate verification context\", grpc_status:14}\"\n>"
  }
]
```

## Reproduce the supplied patch

Patch: `OB-UPD-021.patch`; problem card: `OB-UPD-021.yaml`; SHA-256: `d1db3d5c892231e464983ae6d8d4703255daeabf6d00f0448017691f219842bd`. The card records the immutable source/profile, exact settings, running image identities, and actual measurements.

```sh
# From the repository root: two copies of the vendored source, one to patch and one as the control.
mkdir ../quality-source ../quality-control
cp -R third_party/SRE-Marathon-services/online-boutique ../quality-source/
cp -R third_party/SRE-Marathon-services/online-boutique ../quality-control/
cd ../quality-source
git init -q   # so git apply resolves the patch's paths against this directory
git apply --check /path/to/OB-UPD-021.patch
git apply /path/to/OB-UPD-021.patch
```

Deploy the stock pinned online-boutique environment from the image-pin path in the card. Use an isolated namespace containing a frontend and recommendation service; keep backend dependencies pinned and reachable through namespace-local ExternalName aliases. Save its complete Deployment/Service specs before injection. Use the same namespace, read-only dependency routes, Recreate rollout strategy, worker, and settings for control and treatment. The baseline-spec hash is recorded in the card. TT validation gateways set `SPRING_CLOUD_NACOS_DISCOVERY_REGISTER_ENABLED=false` and a unique application name to preserve the stock discovery membership.

Build both the unmodified control and patched source with the unchanged upstream Dockerfile and requirements:

```sh
docker build -t quality/ob-upd-021:control ../quality-control/online-boutique/src/recommendationservice
docker build -t quality/ob-upd-021:fault online-boutique/src/recommendationservice
kind load docker-image --name mirage quality/ob-upd-021:control quality/ob-upd-021:fault
kubectl -n <validation-namespace> set image deployment/recommendationservice server=quality/ob-upd-021:control
```

After a 300-second healthy control, inject the built patched image:

```sh
kubectl -n <validation-namespace> set image deployment/recommendationservice server=quality/ob-upd-021:fault
```

The patch edits the original Helm/deployment settings. Apply only the affected resource using the pinned profile. Equivalent exact field changes used in measurement:

```sh
kubectl -n <validation-namespace> set env deployment/recommendationservice CATALOG_TRANSPORT=tls
```

Run the example with ordinary application requests. Start each port-forward in a separate terminal; run grpcurl from the pinned source repository root. The example is a probe of the supplied patch, not a generator.

```sh
kubectl -n <validation-namespace> port-forward svc/recommendationservice 18080:8080
grpcurl -plaintext -import-path online-boutique/protos -proto demo.proto -d '{"user_id": "acaad68e-5396-44b3-a535-5d55252f4693", "product_ids": []}' localhost:18080 hipstershop.RecommendationService/ListRecommendations
kubectl -n <validation-namespace> port-forward svc/frontend 18081:80
curl -i -H 'Cookie: shop_session-id=acaad68e-5396-44b3-a535-5d55252f4693' http://localhost:18081/product/OLJCESPC7Z
```

Keep ordinary requests running. The measured fixture issues one request every two seconds; OB additionally issues a product-page or cart-page request every two seconds to exercise its ordinary frontend consumer. The all-products cart fixture writes and clears only its new validation session; catalogue/transport queries remain read-only. Wait for Running/Ready before the 300-second treatment. Restore the exact saved Deployment/Service specs and original image, then verify healthy responses and absence of the selected failure message before deleting this case’s host and kind images.

## Actual validation

Control: 0/150 failed in 300 seconds. Treatment: 150/150 failed in 300 seconds; 0.0 HTTP 500–599 responses/min and 30.0 conservatively counted native log errors/min. The target remained Ready. Recovery: 0/10 failed; expected message cleared; saved namespace specs restored exactly.

Expected failure message: `failed to get product recommendations` in `frontend`; absent from control and present in treatment. Native multi-line errors are counted once; duplicate routes are not summed. No error logger or benchmark-ID condition is added by the patch.

Configuration cases first discover the message, restore and clear it, then repeat the identical change independently for the full paired verification.

The existing Director executed scheduled apply and revert with a 330-second active interval after successful rollout. Task-local standard image/configuration operations were used; automatic catalog registration and benchmark certification remain separate. Five-seed variance and scoring readiness are not claimed.

Owned source images removed from host and kind: True. Raw build/request/log/Director/restoration/cleanup receipts remain in the local validation archive.
