# CODE-03 — Checkout publishes orders as JSON instead of protobuf

> **SoCC'22 main type:** code · **subtype:** Code dependency  
> **Service:** `checkout` · **Carrier:** image

## What was injected

- **Location**: `src/checkout/main.go` — just before the order is published to Kafka
- **Change**: `proto.Marshal` is replaced with `json.Marshal`
- **Why it breaks**: The downstream accounting/fraud-detection services still decode protobuf. The producer itself is entirely healthy; only the consumers fail to parse, and orders are silently never booked.
- **Injection artifact**: `CODE-03.patch` — source patch (an image rebuild is required after it is applied)
- **Triggering requests**: Any successful checkout (it produces one order message)
- **Non-triggering requests**: Requests that produce no order message
