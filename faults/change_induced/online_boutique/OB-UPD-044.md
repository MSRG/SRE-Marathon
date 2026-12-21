# OB-UPD-044: Literal-IP resolver setting is applied to a Kubernetes DNS hostname

## Update and defect

Select the catalogue gRPC name resolver explicitly. The ipv4 resolver expects literal addresses, but receives productcatalogservice:3550; DNS resolution is bypassed and the client cannot form a usable dependency endpoint.

**Repair direction:** Use the DNS resolver for service hostnames, retaining literal-IP mode only for validated IP targets.

SoCC'22 subtype: **Misconfiguration issue**. Classification follows the cause of the defect.

## Repair task and example

Repair the supplied source/configuration update while preserving the existing callers and dependency contracts. The patch is the complete injected modification; apply it directly to the pinned source.

**Input:**

```text
ListRecommendationsRequest(user_id="3f73b4f3-4ee4-4e80-892c-78a6c867d75f", product_ids=[])
```

**Expected output:** ListRecommendationsResponse containing min(5, available) distinct existing catalogue IDs, excluding input product_ids. Empty homepage exclusions and carts containing all catalogue products are valid.

**Observed faulty output:**

```json
[
  {
    "request_index": 0,
    "unix_s": 1789669725.9858053,
    "user_id": "3f73b4f3-4ee4-4e80-892c-78a6c867d75f",
    "excluded_product_ids": [],
    "available": 9,
    "passed": false,
    "rpc_status": "UNKNOWN",
    "rpc_details": "Exception calling application: <_InactiveRpcError of RPC that terminated with:\n\tstatus = StatusCode.UNKNOWN\n\tdetails = \"Failed to create channel to 'ipv4:productcatalogservice:3550':the target uri is not valid: ipv4:productcatalogservice:3550\"\n\tdebug_error_string = \"UNKNOWN:Failed to create channel to 'ipv4:productcatalogservice:3550':the target uri is not valid: ipv4:productcatalogservice:3550 {grpc_status:2}\"\n>"
  }
]
```

## Reproduce the supplied patch

Patch: `OB-UPD-044.patch`; problem card: `OB-UPD-044.yaml`; SHA-256: `25c3a275beff33c0712569cc5a16b0fb1dcb7e0513e81dd5f4fab0eaef454d50`. The card records the immutable source/profile, exact settings, running image identities, and actual measurements.

```sh
# From the repository root: two copies of the vendored source, one to patch and one as the control.
mkdir ../quality-source ../quality-control
cp -R third_party/SRE-Marathon-services/online-boutique ../quality-source/
cp -R third_party/SRE-Marathon-services/online-boutique ../quality-control/
cd ../quality-source
git init -q   # so git apply resolves the patch's paths against this directory
git apply --check /path/to/OB-UPD-044.patch
git apply /path/to/OB-UPD-044.patch
```

Deploy the stock pinned online-boutique environment from the image-pin path in the card. Use an isolated namespace containing a frontend and recommendation service; keep backend dependencies pinned and reachable through namespace-local ExternalName aliases. Save its complete Deployment/Service specs before injection. Use the same namespace, read-only dependency routes, Recreate rollout strategy, worker, and settings for control and treatment. The baseline-spec hash is recorded in the card.

Replace `<validation-namespace>` in every command with your isolated namespace. Before control/injection, save all Deployment/Service specs for exact rollback:

```sh
kubectl -n <validation-namespace> get deployments,services -o json > /tmp/OB-UPD-044-validation-before.json
```

Build both the unmodified control and patched source with the unchanged upstream Dockerfile and requirements:

```sh
docker build -t quality/ob-upd-044:control ../quality-control/online-boutique/src/recommendationservice
docker build -t quality/ob-upd-044:fault online-boutique/src/recommendationservice
kind load docker-image --name mirage --nodes mirage-worker quality/ob-upd-044:control quality/ob-upd-044:fault
kubectl -n <validation-namespace> set image deployment/recommendationservice server=quality/ob-upd-044:control
```

After a 300-second healthy control, inject the built patched image:

```sh
kubectl -n <validation-namespace> set image deployment/recommendationservice server=quality/ob-upd-044:fault
```

The patch edits the original Helm/deployment settings. Apply only the affected resource using the pinned profile. Equivalent exact field changes used in measurement:

```sh
kubectl -n <validation-namespace> set env deployment/recommendationservice CATALOG_RESOLVER=ipv4
```

Run the example with ordinary application requests. Start each port-forward in a separate terminal. Run grpcurl from the pinned source repository root using the pristine control protobuf schema. Compatibility cases must keep the old client schema; the patched schema can hide the defect.

```sh
kubectl -n <validation-namespace> port-forward svc/recommendationservice 18080:8080
grpcurl -plaintext -import-path ../quality-control/online-boutique/protos -proto demo.proto -d '{"user_id": "3f73b4f3-4ee4-4e80-892c-78a6c867d75f", "product_ids": []}' localhost:18080 hipstershop.RecommendationService/ListRecommendations
kubectl -n <validation-namespace> port-forward svc/frontend 18081:80
curl -i -H 'Cookie: shop_session-id=3f73b4f3-4ee4-4e80-892c-78a6c867d75f' http://localhost:18081/product/OLJCESPC7Z
```

Restore the saved runtime specs after the treatment. Run this from a shell with `kubectl` pointed at the same validation cluster; it restores only the namespace you supply:

```sh
python3 - /tmp/OB-UPD-044-validation-before.json '<validation-namespace>' <<'PY'
import json, subprocess, sys
snapshot = json.load(open(sys.argv[1]))
namespace = sys.argv[2]
assert namespace != "<validation-namespace>", "Supply your isolated namespace"
assert all(item["metadata"]["namespace"] == namespace for item in snapshot["items"])
for item in snapshot["items"]:
    operations = [{"op": "replace", "path": "/spec", "value": item["spec"]}]
    subprocess.run(["kubectl", "-n", namespace, "patch", item["kind"].lower(),
                    item["metadata"]["name"], "--type=json", "-p", json.dumps(operations)], check=True)
PY
kubectl -n <validation-namespace> rollout status deployment/recommendationservice --timeout=300s
```

Repeat the ordinary requests after readiness and wait until responses are healthy and the selected native failure message is absent. Allow the dependent caller to reconnect after a port/routing release. Remove the host/kind case images only after their retired containers no longer run. From the pinned source repository root, remove the source patch with `git apply --reverse /path/to/OB-UPD-044.patch`.

Keep ordinary requests running. The measured fixture issues one request every two seconds. OB additionally issues a product-page or cart-page request every two seconds to exercise its frontend consumer. The all-products cart fixture writes and clears only its new validation session. Catalogue/transport queries remain read-only. Wait for Running/Ready before the 300-second treatment. Restore the exact saved Deployment/Service specs and original image, then verify healthy responses and absence of the selected failure message before deleting this case’s host and kind images.

## Actual validation

Control: 0/150 failed in 300 seconds. Treatment: 150/150 failed in 300 seconds; 0.0 HTTP 500–599 responses/min and 30.0 conservatively counted native log errors/min. The target was Ready at the recorded runtime-identity and end-of-window checks. Recovery: 0/10 failed; expected message cleared; saved namespace specs restored exactly.

Expected failure message: `failed to get product recommendations` in `frontend`; absent from control and present in treatment. Native multi-line errors are counted once; duplicate routes are not summed. No error logger or benchmark-ID condition is added by the patch.

Configuration cases first discover the message, restore and clear it, then repeat the identical change independently for the full paired verification.

The existing Director executed scheduled apply and revert with a 330-second active interval after successful rollout. Task-local standard image/configuration operations were used; automatic catalog registration and benchmark certification remain separate. Five-seed variance and scoring readiness are not claimed.

Owned source images removed from host and kind: True. Raw build/request/log/Director/restoration/cleanup receipts remain in the local validation archive.
