# CFG-MIS-01 — Payment Service targetPort points at a non-listening port

> **SoCC'22 main type:** configuration · **subtype:** Misconfiguration issue  
> **Service:** `payment` · **Carrier:** Kubernetes `Service` `targetPort`
>
> **cluster-scoped** — a Service cannot be confined to one worker, unlike every other artifact here.

## What was injected

- **Location**: The caller's (checkout service) upstream address configuration
- **Change**: The payment service address points at a port nothing is listening on
- **Why it breaks**: The configured value is simply invalid for this deployment, so the call fails to connect outright.
- **Injection artifact**: `CFG-MIS-01.json` — Kubernetes config injection (image unchanged; only the Service / Deployment configuration is edited)
- **Triggering requests**: Any checkout that requires payment
- **Non-triggering requests**: Browsing requests that never reach payment

> ⚠️ **Carrier note**: This round injects the Service `targetPort` on real Kubernetes, no longer a compose equivalent. Measurement surfaced a semantic that only a real cluster exposes: **changing `targetPort` only takes effect for new connections**. The long-lived connections the caller already holds are unaffected, so the fault is a dud — `targetPort` changed, the EndpointSlice updated, and checkout still returned 200. Recycling the backend Pod to force reconnection made the same request return 500 immediately. The injection therefore includes one backend Pod recycle, which is exactly how this class of misconfiguration surfaces in production: the configuration has been wrong all along, and it only blows up at the next Pod rotation.
