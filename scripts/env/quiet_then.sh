#!/usr/bin/env bash
# quiet_then.sh <ALERT_PREFIX> <namespace> <log> <command...>
#
# The quiet gate. Waits until no alert whose name starts with ALERT_PREFIX is firing or pending and
# every deployment in <namespace> is fully available (up to 20 minutes), then runs the command
# detached from this shell with its output in <log>.
#
# Nothing may be injected into a namespace that is already unhappy. An alert firing when a
# measurement starts is baseline noise, so the fault measured behind it reads as "fires no pack
# alert" and is refused for the wrong reason; and a revert's rollout on this host waits on the
# crash-looping controller-manager, so "reverted" and "quiet" can be ten minutes apart.
#
# Environment:
#   SKIP_ALERTS  a full-match regex of alert names this gate does not wait for. Both applications
#                need their restart rule named here, for different reasons that both come down to
#                the rule's ten-minute lookback:
#                  SKIP_ALERTS=TTPodContainerRestarting — Train Ticket's ticket-office pod restarts
#                    chronically, so the rule never goes quiet at all;
#                  SKIP_ALERTS=OBPodContainerRestarting — Online Boutique's fires for ten minutes
#                    after any card that restarts a container, and `increase(...[10m])` keeps
#                    reporting for a pod that has since been deleted, while every deployment is
#                    Running and ready.
#                What this gate is for is a namespace that is *currently* unhappy, which the
#                deployment check answers. Skipping a rule here does not weaken any measurement:
#                `scripts/sweep_cards.py --skip-alerts` is a separate knob, and the sweep's evidence
#                rule already requires an alert to name the card's own target, so a
#                restart alert about one deployment can never be evidence about another.
#                Keep this empty for a scored episode or a null run, where an alert firing at t0 is
#                baseline noise the harness credits by rule name.
#   WORKTREE     where the command runs; defaults to this checkout.
set -u
prefix="$1"; namespace="$2"; log="$3"; shift 3
worktree="${WORKTREE:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
for i in $(seq 1 80); do
  alerts=$(curl -s 'http://127.0.0.1:9090/api/v1/alerts' | python3 -c "
import sys, json
import os, re
skip = os.environ.get('SKIP_ALERTS', '')
print(sorted({a['labels']['alertname'] for a in json.load(sys.stdin)['data']['alerts'] if a['labels']['alertname'].startswith('$prefix') and not (skip and re.fullmatch(skip, a['labels']['alertname']))}))" 2>/dev/null)
  notready=$(kubectl -n "$namespace" get deploy --no-headers 2>/dev/null | awk '{split($2,a,"/"); if (a[1]!=a[2]) c++} END {print c+0}')
  [ $((i % 4)) -eq 0 ] && echo "t=$((i*15))s alerts=$alerts not-ready=$notready"
  if [ "$alerts" = "[]" ] && [ "$notready" = "0" ]; then
    echo "quiet after $((i*15))s; launching"
    : > "$log"
    setsid nohup bash -c "cd \"$worktree\" && $*; echo EXIT=\$?" > "$log" 2>&1 &
    sleep 1
    exit 0
  fi
  sleep 15
done
echo "never quiet: alerts=$alerts not-ready=$notready"
exit 1
