#!/usr/bin/env bash
# Destroy the MIRAGE kind cluster. DESTRUCTIVE — requires --yes (per /env confirmation
# rules; a teardown during a live shift trial invalidates that trial).
set -euo pipefail

[[ "${1:-}" == "--yes" ]] || {
  echo "down.sh destroys cluster 'mirage' and everything on it. Re-run with --yes to confirm." >&2
  exit 1
}
kind delete cluster --name mirage
echo "down: cluster 'mirage' deleted"
