# CODE-01 — Checkout hardcodes order-total currency to USD

> **SoCC'22 main type:** code · **subtype:** Code change or buggy features  
> **Service:** `checkout` · **Carrier:** image

## What was injected

- **Location**: `src/checkout/main.go` — `PlaceOrder`
- **Change**: The currency of the order total is hardcoded from `req.UserCurrency` to `"USD"`
- **Why it breaks**: Shipping cost is already localized to the user's currency. On a currency mismatch `money.Sum` returns `ErrMismatchingCurrency`, and `money.Must` panics on any error, so the process crashes.
- **Injection artifact**: `CODE-01.patch` — source patch (an image rebuild is required after it is applied)
- **Triggering requests**: Any checkout in a non-USD currency (the load generator continuously injects CAD orders)
- **Non-triggering requests**: USD checkouts — the hardcoded value happens to equal the requested value, so the same line of code runs but is harmless
