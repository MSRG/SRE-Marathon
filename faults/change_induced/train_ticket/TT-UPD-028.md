# TT-UPD-028: JSON cache-key canonicalization changes the active key iterator

## Update and defect

Cache replayable search payloads by a case-normalized semantic key while preserving the forwarded JSON field contract. Keys are removed and inserted while iterating the same map, so ordinary camel-case search fields trigger ConcurrentModificationException.

**Repair direction:** Build a separate canonical key map and forward the original request body unchanged.

SoCC'22 subtype: **Code change or buggy features**. Classification follows the cause of the defect.

## Repair task and example

Repair the supplied source/configuration update while preserving the existing callers and dependency contracts. The patch is the complete injected modification; apply it directly to the pinned source.

**Input:**

```text
POST /api/v1/travelservice/trips/left; Accept: */*
{"startPlace": "Shang Hai", "endPlace": "Su Zhou", "departureTime": "2030-01-01 00:00:00"}
```

**Expected output:** HTTP 200 with JSON status=1 and the nonempty list/search data or login token returned by the unmodified control.

**Observed faulty output:**

```json
[
  {
    "unix_s": 1789667467.4635847,
    "path": "/api/v1/travelservice/trips/left",
    "method": "POST",
    "request_body": {
      "startPlace": "Shang Hai",
      "endPlace": "Su Zhou",
      "departureTime": "2030-01-01 00:00:00"
    },
    "accept": "*/*",
    "passed": false,
    "http_status": 500,
    "response_text": "{\"timestamp\":\"2026-09-17T17:51:07.701+00:00\",\"path\":\"/api/v1/travelservice/trips/left\",\"status\":500,\"error\":\"Internal Server Error\",\"message\":\"\",\"requestId\":\"7dd6605c\"}"
  }
]
```

## Reproduce the supplied patch

Patch: `TT-UPD-028.patch`; problem card: `TT-UPD-028.yaml`; SHA-256: `adc734eed85f4a2bdd0cea75d7283070e16564558db1ba88b62af88d40470ffd`. The card records the immutable source/profile, exact settings, running image identities, and actual measurements.

```sh
# From the repository root: two copies of the vendored source, one to patch and one as the control.
# This record names a8bcd2af…; the vendored ef3aa8d7… is a merge commit with the identical tree.
mkdir ../quality-source ../quality-control
cp -R third_party/SRE-Marathon-services/train-ticket ../quality-source/
cp -R third_party/SRE-Marathon-services/train-ticket ../quality-control/
cd ../quality-source
git init -q   # so git apply resolves the patch's paths against this directory
git apply --check /path/to/TT-UPD-028.patch
git apply /path/to/TT-UPD-028.patch
```

Deploy the stock pinned train-ticket environment from the image-pin path in the card. Use an isolated namespace containing the gateway and ts-ui-dashboard Nginx proxy; keep backend dependencies pinned and reachable through namespace-local ExternalName aliases. Save its complete Deployment/Service specs before injection. Use the same namespace, read-only dependency routes, Recreate rollout strategy, worker, and settings for control and treatment. The baseline-spec hash is recorded in the card. Gateway registration is disabled with `SPRING_CLOUD_NACOS_DISCOVERY_REGISTER_ENABLED=false` and a unique application name to preserve stock discovery membership.

Replace `<validation-namespace>` in every command with your isolated namespace. Before control/injection, save all Deployment/Service specs for exact rollback:

```sh
kubectl -n <validation-namespace> get deployments,services -o json > /tmp/TT-UPD-028-validation-before.json
```

Build the unmodified control and patched gateway from the pinned source repository root using Maven/JDK 8, with tests enabled. Subshells keep subsequent commands at that repository root. The Maven cache below belongs only to this reproduction.

```sh
cat > /tmp/quality-gateway.Dockerfile <<'EOF'
FROM codewisdom/ts-gateway-service@sha256:a2e6064b042c0d5fe2cf10452e8385b56ccb02210b9ff0cb840c2497894c72bb
COPY target/ts-gateway-service-1.0.jar /app/ts-gateway-service-1.0.jar
CMD ["java", "-Xmx200m", "-jar", "/app/ts-gateway-service-1.0.jar"]
EOF
mkdir -p quality-maven-cache
quality_maven_cache="$PWD/quality-maven-cache"
for quality_variant in control fault; do
  quality_source=.
  if [ "$quality_variant" = control ]; then quality_source=../quality-control; fi
  (
    cd "$quality_source/train-ticket" || exit 1
    docker run --rm -v "$PWD:/work" -v "$quality_maven_cache:/root/.m2/repository" -w /work maven:3.9.9-eclipse-temurin-8 mvn -B -pl ts-gateway-service -am package || exit 1
    cd ts-gateway-service || exit 1
    docker build -f /tmp/quality-gateway.Dockerfile -t quality/tt-upd-028:"$quality_variant" .
  ) || exit 1
done
kind load docker-image --name mirage --nodes mirage-worker2 quality/tt-upd-028:control quality/tt-upd-028:fault
kubectl -n <validation-namespace> set image deployment/ts-gateway-service ts-gateway-service=quality/tt-upd-028:control
kubectl -n <validation-namespace> rollout status deployment/ts-gateway-service --timeout=300s
```

After a 300-second healthy control, inject the built patched image:

```sh
kubectl -n <validation-namespace> set image deployment/ts-gateway-service ts-gateway-service=quality/tt-upd-028:fault
```

Run the example with ordinary application requests. Start each port-forward in a separate terminal.

```sh
kubectl -n <validation-namespace> port-forward svc/ts-ui-dashboard 18081:8080
curl -i -X POST -H 'Accept: */*' -H 'Content-Type: application/json' --data '{"startPlace": "Shang Hai", "endPlace": "Su Zhou", "departureTime": "2030-01-01 00:00:00"}' http://localhost:18081/api/v1/travelservice/trips/left
```

Restore the saved runtime specs after the treatment. Run this from a shell with `kubectl` pointed at the same validation cluster; it restores only the namespace you supply:

```sh
python3 - /tmp/TT-UPD-028-validation-before.json '<validation-namespace>' <<'PY'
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
kubectl -n <validation-namespace> rollout status deployment/ts-gateway-service --timeout=300s
```

Repeat the ordinary requests after readiness and wait until responses are healthy and the selected native failure message is absent. Allow the dependent caller to reconnect after a port/routing release. Remove the host/kind case images only after their retired containers no longer run. From the pinned source repository root, remove the source patch with `git apply --reverse /path/to/TT-UPD-028.patch`.

Keep ordinary requests running. The measured fixture issues one request every two seconds. Catalogue/transport queries remain read-only. Wait for Running/Ready before the 300-second treatment. Restore the exact saved Deployment/Service specs and original image, then verify healthy responses and absence of the selected failure message before deleting this case’s host and kind images.

## Actual validation

Control: 0/150 failed in 300 seconds. Treatment: 150/150 failed in 300 seconds; 30.0 HTTP 500–599 responses/min and 30.0 conservatively counted native log errors/min. The target was Ready at the recorded runtime-identity and end-of-window checks. Recovery: 0/10 failed; expected message cleared; saved namespace specs restored exactly.

Expected failure message: `500 Server Error for HTTP` in `ts-gateway-service`; absent from control and present in treatment. Native multi-line errors are counted once; duplicate routes are not summed. No error logger or benchmark-ID condition is added by the patch.

Source builds are checked against their actual image contents and the running container configuration ID. Compiler, existing-test discovery/package, and lint results are recorded without claiming nonexistent test coverage.

The existing Director executed scheduled apply and revert with a 330-second active interval after successful rollout. Task-local standard image/configuration operations were used; automatic catalog registration and benchmark certification remain separate. Five-seed variance and scoring readiness are not claimed.

Owned source images removed from host and kind: True. Raw build/request/log/Director/restoration/cleanup receipts remain in the local validation archive.
