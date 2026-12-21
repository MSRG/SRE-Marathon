# CODE-04 — Payment dereferences absent span under OTEL_SDK_DISABLED

> **SoCC'22 main type:** code · **subtype:** Datatype, validation, exception handling  
> **Service:** `payment` · **Carrier:** image

## What was injected

- **Location**: `src/payment/index.js` — `chargeServiceHandler`
- **Change**: Reverts upstream fix PR #2129: the `span?.` null guard is changed back to `span.`
- **Why it breaks**: Under the legitimate `OTEL_SDK_DISABLED=true` mode there is no active span; the unguarded dereference raises a `TypeError` and the payment process crashes.
- **Injection artifact**: `CODE-04.patch` — source patch (an image rebuild is required after it is applied)
- **Triggering requests**: Charge requests with the SDK disabled (an upstream-supported, legitimate operating mode, not a misconfiguration)
- **Non-triggering requests**: With the SDK enabled the same image works normally
