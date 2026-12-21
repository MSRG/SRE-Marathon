# CODE-05 — Frontend cart gateway sends renamed key cartItem

> **SoCC'22 main type:** code · **subtype:** Backward code compatibility  
> **Service:** `frontend` · **Carrier:** image

## What was injected

- **Location**: `src/frontend/gateways/rpc/Cart.gateway.ts`
- **Change**: The field name `item` is renamed to `cartItem` on the call to the cart service
- **Why it breaks**: The generated encoder only writes the field when `item !== undefined`, so after the rename the field never goes on the wire; the server receives an empty object, and the dereference happens outside the `try` block, producing an uncaught null-reference exception.
- **Injection artifact**: `CODE-05.patch` — source patch (an image rebuild is required after it is applied)
- **Triggering requests**: Any add-to-cart request
- **Non-triggering requests**: Viewing the cart and emptying the cart (untouched by the rename)
