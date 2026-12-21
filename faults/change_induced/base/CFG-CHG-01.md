# CFG-CHG-01 — Payment listener port changed without updating the Service

> **SoCC'22 main type:** configuration · **subtype:** Configuration change  
> **Service:** `payment` · **Carrier:** Deployment environment variable

## What was injected

- **Location**: The payment service's listen-port configuration
- **Change**: The payment listen port is changed, but the caller's address is not updated in step
- **Why it breaks**: The new configuration is valid on its own, but the party depending on it was not changed in coordination, leaving an inconsistency.
- **Injection artifact**: `CFG-CHG-01.json` — Kubernetes config injection (image unchanged; only the Service / Deployment configuration is edited)
- **Triggering requests**: Any checkout that requires payment
- **Non-triggering requests**: Browsing requests that never reach payment

> ⚠️ **Carrier note**: This round injects on real Kubernetes: the Deployment's `PAYMENT_PORT` is changed and a rolling update completes, while the Service's `targetPort` stays as it was, leaving the port contract inconsistent.
