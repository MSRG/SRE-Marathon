# Train Ticket image pin

Train Ticket is not rebuilt. `manifests.py` reads upstream's manifests at the pinned tree and
renders them. `pin_images.py` records registry digests in `image-pin.json`. When that pin is
already in the tree, a fresh machine pulls each `name@digest` and tags it for the manifests; the
registry tag is not resolved again. Tags are resolved only to create a pin, and a tag whose
digest has moved is then refused. Manifests are referenced by tag with `IfNotPresent`, because an
image loaded into kind cannot be resolved by digest.

Both the manifests and the image tags come from `third_party/SRE-Marathon-services/`
(`SOURCE_COMMIT`, or a checkout named by `MIRAGE_SERVICES_REPO`). Upstream snapshot:
`FudanSELab/train-ticket` commit `313886e9`. Manifests:
`train-ticket/deployment/kubernetes-manifests/quickstart-k8s/yamls/`. `deploy.py` refuses a
checkout whose tree differs from the pin.

## What the renderer sets

- Namespace `train-ticket-b` on zone `z-b`, or `--site z-a` for `train-ticket-a`
- Java pods: an init container copies the javaagent `2.31.1` into an emptyDir, `JAVA_TOOL_OPTIONS` loads it, OTLP to the namespace's `otel-collector` alias. Memory limit 1Gi, gateway 2Gi
- Services are ClusterIP
- Infrastructure: one MySQL 5.7.44, one Nacos 2.0.1 standalone, upstream's RabbitMQ image
- Workload: `workload/locustfile.py` against `ts-ui-dashboard:8080`
- Dropped, because nothing calls them: `ts-food-delivery-service`, `ts-wait-order-service`

## Deploy order

1. Configuration and Services. The dashboard resolves the gateway name once at start.
2. Infrastructure. Nacos must be Ready before any Java pod.
3. `ts-station-service` alone, as the canary.
4. Three waves of the remaining Deployments, the dashboard last.
5. Locust.

```bash
uv run python envs/apps/train-ticket/pin_images.py --pull-only
uv run python envs/apps/train-ticket/pin_images.py --load-only
uv run python envs/apps/train-ticket/deploy.py --render
uv run python envs/apps/train-ticket/deploy.py
```

Image digests are in `image-pin.json`.
