#!/usr/bin/env bash
# Uncordon a site's owner zone and run controlled failback (inverse of evacuate.sh).
# Example: bash scripts/env/restore-zone.sh z-a
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SITE="${1:-}"
if [[ -z "${SITE}" || "${SITE}" == -* ]]; then
  cat <<EOF
usage: bash scripts/env/restore-zone.sh <site-id> [--no-wait]

  site-id   from envs/apps/astronomy-shop/sites.json (z-a or z-b)
  --no-wait return after failback without waiting for served_by=active

Pair with: bash scripts/env/evacuate.sh <site-id>
EOF
  exit 2
fi
shift

exec uv run python "$ROOT/scripts/env/site_ops.py" restore "$SITE" "$@"
