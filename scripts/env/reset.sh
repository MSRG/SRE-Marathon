#!/usr/bin/env bash
# Recreate the MIRAGE cluster from scratch. DESTRUCTIVE — requires --yes (per /env rules).
set -euo pipefail

[[ "${1:-}" == "--yes" ]] || {
  echo "reset.sh = down + up (destroys all cluster state). Re-run with --yes to confirm." >&2
  exit 1
}
bash "$(dirname "${BASH_SOURCE[0]}")/down.sh" --yes
bash "$(dirname "${BASH_SOURCE[0]}")/up.sh"
