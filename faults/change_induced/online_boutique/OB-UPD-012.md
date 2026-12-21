# OB-UPD-012: Sampling validation fails when the cart contains the entire catalogue

## Update and defect

Make the sampler always fill the configured response budget. The availability clamp is removed, so a valid all-products cart requests five samples from an empty population.

SoCC'22 subtype: **Datatype, validation, exception handling**. Classification follows the cause of the defect.

## Repair task and example

Repair the supplied source/configuration update while preserving the existing callers and dependency contracts. The patch is the complete injected modification; apply it directly to the pinned source.

**Input:**

```text
ListRecommendationsRequest(user_id="d6a8fa98-c32c-4da4-95ca-c460c6bfe2de", product_ids=["OLJCESPC7Z", "66VCHSJNUP", "1YMWWN1N4O", "L9ECAV7KIM", "2ZYFJ3GM2N", "0PUK6V6EV0", "LS4PSXUNUM", "9SIQT8TOJO", "6E92ZMYYFZ"])
```

**Expected output:** ListRecommendationsResponse containing min(5, available) distinct existing catalogue IDs, excluding input product_ids. Empty homepage exclusions and carts containing all catalogue products are valid.

**Observed faulty output:**

```json
[
  {
    "request_index": 0,
    "unix_s": 1789653082.2042456,
    "user_id": "d6a8fa98-c32c-4da4-95ca-c460c6bfe2de",
    "excluded_product_ids": [
      "OLJCESPC7Z",
      "66VCHSJNUP",
      "1YMWWN1N4O",
      "L9ECAV7KIM",
      "2ZYFJ3GM2N",
      "0PUK6V6EV0",
      "LS4PSXUNUM",
      "9SIQT8TOJO",
      "6E92ZMYYFZ"
    ],
    "available": 0,
    "passed": false,
    "rpc_status": "UNKNOWN",
    "rpc_details": "Exception calling application: Sample larger than population or is negative"
  }
]
```

## Reproduce the supplied patch

Patch: `OB-UPD-012.patch`; problem card: `OB-UPD-012.yaml`; SHA-256: `64f68486bc071a22bc87a2c430baac5a5fa6ae9ef7f16fedbc709e939439884c`. The card records the immutable source/profile, exact settings, running image identities, and actual measurements.

```sh
# From the repository root: two copies of the vendored source, one to patch and one as the control.
mkdir ../quality-source ../quality-control
cp -R third_party/SRE-Marathon-services/online-boutique ../quality-source/
cp -R third_party/SRE-Marathon-services/online-boutique ../quality-control/
cd ../quality-source
git init -q   # so git apply resolves the patch's paths against this directory
git apply --check /path/to/OB-UPD-012.patch
git apply /path/to/OB-UPD-012.patch
```

Deploy the stock pinned online-boutique environment from the image-pin path in the card. Use an isolated namespace containing a frontend and recommendation service; keep backend dependencies pinned and reachable through namespace-local ExternalName aliases. Save its complete Deployment/Service specs before injection. Use the same namespace, read-only dependency routes, Recreate rollout strategy, worker, and settings for control and treatment. The baseline-spec hash is recorded in the card. TT validation gateways set `SPRING_CLOUD_NACOS_DISCOVERY_REGISTER_ENABLED=false` and a unique application name to preserve the stock discovery membership.

Build both the unmodified control and patched source with the unchanged upstream Dockerfile and requirements:

```sh
docker build -t quality/ob-upd-012:control ../quality-control/online-boutique/src/recommendationservice
docker build -t quality/ob-upd-012:fault online-boutique/src/recommendationservice
kind load docker-image --name mirage quality/ob-upd-012:control quality/ob-upd-012:fault
kubectl -n <validation-namespace> set image deployment/recommendationservice server=quality/ob-upd-012:control
```

After a 300-second healthy control, inject the built patched image:

```sh
kubectl -n <validation-namespace> set image deployment/recommendationservice server=quality/ob-upd-012:fault
```

The ordinary frontend request is `GET /cart` with cookie `shop_session-id=d6a8fa98-c32c-4da4-95ca-c460c6bfe2de`. Empty-exclusion cases use this new session cart empty. For the all-products boundary, add each catalogue SKU once through the normal CartService/AddItem API or storefront cart form; retain this complete cart in control, treatment, and recovery, then empty only this validation session. Other user carts are not touched.

Run the example with ordinary application requests. Start each port-forward in a separate terminal; run grpcurl from the pinned source repository root. The example is a probe of the supplied patch, not a generator.

```sh
kubectl -n <validation-namespace> port-forward svc/recommendationservice 18080:8080
grpcurl -plaintext -import-path online-boutique/protos -proto demo.proto -d '{"user_id": "d6a8fa98-c32c-4da4-95ca-c460c6bfe2de", "product_ids": ["OLJCESPC7Z", "66VCHSJNUP", "1YMWWN1N4O", "L9ECAV7KIM", "2ZYFJ3GM2N", "0PUK6V6EV0", "LS4PSXUNUM", "9SIQT8TOJO", "6E92ZMYYFZ"]}' localhost:18080 hipstershop.RecommendationService/ListRecommendations
kubectl -n <validation-namespace> port-forward svc/frontend 18081:80
curl -i -H 'Cookie: shop_session-id=d6a8fa98-c32c-4da4-95ca-c460c6bfe2de' http://localhost:18081/cart
```

Keep ordinary requests running. The measured fixture issues one request every two seconds; OB additionally issues a product-page or cart-page request every two seconds to exercise its ordinary frontend consumer. The all-products cart fixture writes and clears only its new validation session; catalogue/transport queries remain read-only. Wait for Running/Ready before the 300-second treatment. Restore the exact saved Deployment/Service specs and original image, then verify healthy responses and absence of the selected failure message before deleting this case’s host and kind images.

## Actual validation

Control: 0/150 failed in 300 seconds. Treatment: 150/150 failed in 300 seconds; 0.0 HTTP 500–599 responses/min and 30.0 conservatively counted native log errors/min. The target remained Ready. Recovery: 0/10 failed; expected message cleared; saved namespace specs restored exactly.

Expected failure message: `failed to get product recommendations` in `frontend`; absent from control and present in treatment. Native multi-line errors are counted once; duplicate routes are not summed. No error logger or benchmark-ID condition is added by the patch.

Source builds are checked against their actual image contents and the running container configuration ID. Compiler, existing-test discovery/package, and lint results are recorded without claiming nonexistent test coverage.

The existing Director executed scheduled apply and revert with a 330-second active interval after successful rollout. Task-local standard image/configuration operations were used; automatic catalog registration and benchmark certification remain separate. Five-seed variance and scoring readiness are not claimed.

Owned source images removed from host and kind: True. Raw build/request/log/Director/restoration/cleanup receipts remain in the local validation archive.
