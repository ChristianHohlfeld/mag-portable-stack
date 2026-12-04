#!/usr/bin/env bash
# Read-only health check (mag-stack-check.timer). Short probes only.
# A bot that is downloading, loading, paused or stopped is a normal state:
# it is printed, never an error. Only the room and its ingress must be up.
set -euo pipefail
systemctl is-active --quiet mag-120.service nginx.service tailscaled.service
for unit in mag-audit-gateway.service mag-modeld.service; do
  if systemctl cat "$unit" >/dev/null 2>&1; then systemctl is-active --quiet "$unit"; fi
done
curl --noproxy '*' --fail --silent --show-error --max-time 5 -o /dev/null http://127.0.0.1:8766/readyz
if [[ -r /run/mag-models/status.json ]]; then
  if [[ -r /var/lib/magbot/room/bots.json ]]; then
    jq -r --slurpfile bots /var/lib/magbot/room/bots.json '
      ($bots[0] // [] | map({(.id): .name}) | add // {}) as $names |
      .bots | to_entries[] |
      "model \($names[.key] // .key): \(.value.state)" +
      (if .value.detail != "" then " (\(.value.detail))" else "" end)' \
      /run/mag-models/status.json 2>/dev/null || true
  else
    jq -r '.bots | to_entries[] | "model \(.key): \(.value.state)" + (if .value.detail != "" then " (\(.value.detail))" else "" end)' \
      /run/mag-models/status.json 2>/dev/null || true
  fi
fi
# forma (ops/forma, optional): the bridge for the room's forma plugin. Printed, never an error.
if systemctl cat mag-forma.service >/dev/null 2>&1; then
  if forma=$(curl --noproxy '*' --fail --silent --max-time 15 http://127.0.0.1:8797/api/forma/health 2>/dev/null); then
    echo "forma: $(jq -r 'if .ok then "ok \(.version)" else "not ready" end' <<<"$forma" 2>/dev/null || echo ok)"
  else
    echo 'forma: not answering (journalctl -u mag-forma)'
  fi
fi
echo ok
