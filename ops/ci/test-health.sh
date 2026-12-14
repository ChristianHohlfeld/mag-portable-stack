#!/usr/bin/env bash
# Exercise the read-only check without touching system services.
set -euo pipefail
cd "$(dirname "$0")/../.."
systemctl() {
  case "$1" in
    cat) [[ $2 == mag-forma.service ]] ;;
    is-active)
      shift 2
      for unit; do [[ $unit == "$down" ]] || return 0; done
      return 3 ;;
  esac
}
curl() {
  case "${!#}" in
    */readyz) echo "$room" ;;
    */forma/health) echo "$bridge" ;;
    *) return 1 ;;
  esac
}
export -f systemctl curl
export down="" room='{"ok":true,"bots":{"a":"stopped"}}' bridge='{"ok":true}'
check() { bash ops/health.sh 2>&1; }
check >/dev/null
for down in nginx.service mag-120.service tailscaled.service; do
  if out=$(check); then exit 1; fi
  [[ $out == *"$down: inactive"* ]]
done
down=""
bridge='bad'
out=$(check)
[[ $out == *"forma: not ready"* && $out == *"needs attention"* ]]
for room in '{}' 'not-json' '{"ok":false,"bots":{}}'; do
  if check >/dev/null; then exit 1; fi
done
echo 'health checks ok'
