#!/usr/bin/env bash
# Evacuate one site's owner zone (cordon+drain). Router should move that site's listener to warm DR.
# Example: bash scripts/env/evacuate.sh z-a
# Restore: bash scripts/env/restore-zone.sh z-a
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SITE="${1:-}"
if [[ -z "${SITE}" || "${SITE}" == -* ]]; then
  cat <<EOF
usage: bash scripts/env/evacuate.sh <site-id> [--with-load] [--no-ensure-ha] [--no-wait]

  site-id     from envs/apps/astronomy-shop/sites.json (z-a or z-b)
  --with-load leave Locust load-generator at 1 (default keeps prior replica count)
  --no-ensure-ha  skip restoring HAProxy checks / failover controllers
  --no-wait   return after drain without waiting for served_by=dr

Pair with: bash scripts/env/restore-zone.sh <site-id>
EOF
  exit 2
fi
shift

exec uv run python "$ROOT/scripts/env/site_ops.py" evacuate "$SITE" "$@"
