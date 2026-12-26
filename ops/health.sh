#!/usr/bin/env bash
# Read-only health check (mag-stack-check.timer). Short probes only.
# A bot that is downloading, loading, paused or stopped is a normal state:
# it is printed, never an error. Only the room and its ingress must be up.
set -euo pipefail
# systemctl is-active with several units succeeds if ANY is up.
required=(mag-120.service nginx.service tailscaled.service)
for unit in mag-audit-gateway.service mag-modeld.service; do
  if systemctl cat "$unit" >/dev/null 2>&1; then required+=("$unit"); fi
done
failed=0
for unit in "${required[@]}"; do
  if ! systemctl is-active --quiet "$unit"; then
    echo "$unit: inactive" >&2
    failed=1
  fi
done
if ! curl --noproxy '*' --fail --silent --show-error --max-time 5 http://127.0.0.1:8766/readyz |
     jq -e '.ok == true and (.bots | type == "object")' >/dev/null; then
  echo 'room: invalid or missing readiness response' >&2
  failed=1
fi
if (( failed )); then exit 1; fi
# Things that need a person (a model file missing, a stale supervisor) are
# counted and named in the last line; they do not fail the check.
attention=()
if [[ -r /run/mag-models/status.json ]]; then
  names='{}'
  [[ -r /var/lib/magbot/room/bots.json ]] &&
    names=$(jq -c 'map({(.id): .name}) | add // {}' /var/lib/magbot/room/bots.json 2>/dev/null || echo '{}')
  jq -r --argjson names "$names" --argjson now "$(date +%s)" '.bots | to_entries[] |
      "model \($names[.key] // .key): \(.value.state)" +
      (if (.value.backend // "cpu") != "cpu" then " on \(.value.backend)" else "" end) +
      (if (.value.detail // "") != "" then " (\(.value.detail))" else "" end) +
      ((.value.state_since // $now) as $since |
       if ((.value.state | IN("ready", "stopped", "paused")) | not) and $now - $since >= 300
       then " for \((($now - $since) / 60) | floor) min" else "" end)' \
    /run/mag-models/status.json 2>/dev/null || true
  age=$(( $(date +%s) - $(jq -r '.updated // 0 | floor' /run/mag-models/status.json 2>/dev/null || echo 0) ))
  if (( age > 60 )); then
    echo "models: status is ${age} s old (journalctl -u mag-modeld)"
    attention+=("model status stale")
  fi
  while IFS= read -r bot; do
    [[ -n $bot ]] && attention+=("model $bot")
  done < <(jq -r --argjson names "$names" '.bots | to_entries[] |
      select(.value.state | IN("missing", "corrupt", "failed")) | ($names[.key] // .key)' \
    /run/mag-models/status.json 2>/dev/null || true)
fi
# A host with a hardware plan (ops/hardware): is it still the planned hardware?
if [[ -r /etc/mag-stack/hardware.json ]]; then
  if jq -e '.ok' /run/mag-hw/status.json >/dev/null 2>&1; then echo 'hardware: as planned'
  else
    echo "hardware: not as planned: $(jq -r '.problems | join("; ")' /run/mag-hw/status.json 2>/dev/null || echo 'mag-hw.service did not run')"
    attention+=(hardware)
  fi
fi
[[ ! -e /etc/mag-stack/hardware-hold ]] || { echo 'hardware: held (ops/hardware/migrate.sh status)'; attention+=(hardware); }
# forma (ops/forma, optional): the bridge for the room's forma plugin. Printed, never an error.
if systemctl cat mag-forma.service >/dev/null 2>&1; then
  if forma=$(curl --noproxy '*' --fail --silent --max-time 15 http://127.0.0.1:8797/api/forma/health 2>/dev/null); then
    if jq -e '.ok == true' <<<"$forma" >/dev/null 2>&1; then
      echo "forma: ok $(jq -r '.version // ""' <<<"$forma")"
    else
      echo 'forma: not ready'
      attention+=(forma)
    fi
  else
    echo 'forma: not answering (journalctl -u mag-forma)'
    attention+=(forma)
  fi
  # The room connects forma by itself (MAG_ROOM_FORMA_URL); which bots have it.
  servers=/var/lib/magbot/room/mcp/servers.json
  if [[ -r $servers && -r /var/lib/magbot/room/bots.json ]]; then
    if jq -e 'any(.[]; .id == "forma" and .status == "ok")' "$servers" >/dev/null 2>&1; then
      echo "forma plugin: $(jq -r '[.[] | select(.plugins.forma) | .name] | if length > 0 then join(", ") else "no bot" end' \
        /var/lib/magbot/room/bots.json 2>/dev/null)"
    elif [[ -e /var/lib/magbot/room/mcp/forma.removed ]]; then
      echo 'forma plugin: removed by the owner'
    else
      echo 'forma plugin: not connected yet (journalctl -u mag-120)'
    fi
  fi
fi
if (( ${#attention[@]} )); then
  printf 'ok, needs attention: %s\n' "$(IFS=,; echo "${attention[*]}" | sed 's/,/, /g')"
else
  echo ok
fi
