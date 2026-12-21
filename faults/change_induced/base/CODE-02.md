# CODE-02 — Ad MAX_ADS_TO_SERVE constant 2 -> 0

> **SoCC'22 main type:** code · **subtype:** Flags and constants  
> **Service:** `ad` · **Carrier:** image

## What was injected

- **Location**: `src/ad/src/main/java/oteldemo/AdService.java`
- **Change**: The constant `MAX_ADS_TO_SERVE` is changed from `2` to `0`
- **Why it breaks**: The constant drives both the ad-fetch loop count and the span attribute `app.ads.count`. At 0 the random ad list comes back empty and the ad slot goes silently blank.
- **Injection artifact**: `CODE-02.patch` — source patch (an image rebuild is required after it is applied)
- **Triggering requests**: Ad requests without contextKeys (they take `getRandomAds`, the mutated path)
- **Non-triggering requests**: Targeted ad requests with contextKeys — only while the category actually yields ads. AdService falls back to `getRandomAds` when the category set comes back empty (2.2.0 `AdService.java`, the `if (allAds.isEmpty())` branch), and that fallback does read the constant, so this path is not an unconditional bypass.
