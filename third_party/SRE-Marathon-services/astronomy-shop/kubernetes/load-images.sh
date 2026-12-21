#!/usr/bin/env bash

set -euo pipefail

IMAGES=(
  "ghcr.io/open-telemetry/demo:latest-accounting"
  "ghcr.io/open-telemetry/demo:latest-ad"
  "ghcr.io/open-telemetry/demo:latest-cart"
  "ghcr.io/open-telemetry/demo:latest-checkout"
  "ghcr.io/open-telemetry/demo:latest-currency"
  "ghcr.io/open-telemetry/demo:latest-email"
  "ghcr.io/open-telemetry/demo:latest-flagd-ui"
  "ghcr.io/open-telemetry/demo:latest-fraud-detection"
  "ghcr.io/open-telemetry/demo:latest-frontend"
  "ghcr.io/open-telemetry/demo:latest-frontend-proxy"
  "ghcr.io/open-telemetry/demo:latest-image-provider"
  "ghcr.io/open-telemetry/demo:latest-kafka"
  "ghcr.io/open-telemetry/demo:latest-llm"
  "ghcr.io/open-telemetry/demo:latest-load-generator"
  "ghcr.io/open-telemetry/demo:latest-payment"
  "ghcr.io/open-telemetry/demo:latest-postgresql"
  "ghcr.io/open-telemetry/demo:latest-product-catalog"
  "ghcr.io/open-telemetry/demo:latest-product-reviews"
  "ghcr.io/open-telemetry/demo:latest-quote"
  "ghcr.io/open-telemetry/demo:latest-recommendation"
  "ghcr.io/open-telemetry/demo:latest-shipping"
)

echo "🔄 Loading images into kind cluster…"

for img in "${IMAGES[@]}"; do
  echo "➡️  Loading $img"
  kind load docker-image "$img"
done

echo "✅ All images loaded into kind"
