# CFG-SYNC-01 — Frontend config stuck on stale env key name

> **SoCC'22 main type:** configuration · **subtype:** Configuration sync  
> **Service:** `frontend` · **Carrier:** Deployment environment variable

## What was injected

- **Location**: The frontend service's environment-variable configuration
- **Change**: The configuration is left on the stale key name (the #2031 shape), so the key the new code contract reads resolves to nothing
- **Why it breaks**: The frontend code defaults that variable to an empty string, so when it is missing it silently falls back to an empty address and constructs a client pointing at an empty target.
- **Injection artifact**: `CFG-SYNC-01.json` — Kubernetes config injection (image unchanged; only the Service / Deployment configuration is edited)
- **Triggering requests**: Any request that goes through checkout
- **Non-triggering requests**: Browsing requests that never reach checkout
