#!/usr/bin/env bash
# Full acceptance, separate from the lightweight room monitor.
set -euo pipefail
export LC_ALL=C
profile=${1:?profile}
probe() { curl --noproxy '*' -fsS --max-time 10 --retry 3 --retry-connrefused "http://127.0.0.1:$1"; }
units=(mag-120 mag-audit-gateway mag-audit-webproxy mag-modeld mag-stt mag-browser-webrtc gitea nginx tailscaled mag-hw)
if [[ $profile != standard ]]; then
  if [[ $profile == move || -e /etc/netplan/95-mag-lan.yaml ]]; then bash "$(dirname "$0")/../network/lan.sh" --check; fi
  units+=(mag-idol mag-bambu mag-bambu-dhcp s23-api s23-public)
  probe 8793/api/idol/health | jq -e '.ok==true and .resumable' >/dev/null
  probe 8700/health | jq -e '.ok==true' >/dev/null
  [[ $(curl --noproxy '*' --max-time 10 -sS -o /dev/null -w '%{http_code}' http://127.0.0.1:8720/) == 401 ]]
  bash "$(dirname "$0")/../host/firewall.sh" check
  bash "$(dirname "$0")/../network/install.sh" accept
fi
for unit in "${units[@]}"; do systemctl is-active --quiet "$unit.service" || { echo "$unit inactive"; exit 1; }; done
probe 8194/health | jq -e '.ok==true and (.engine|length)>0' >/dev/null
jq -e 'now-.updated|.>=0 and .<=60' /run/mag-models/status.json >/dev/null
[[ $profile != move ]] || exit 0
bots=/var/lib/magbot/room/bots.json
jq -e 'length>0 and all(.[];.vm|test("^agent[0-9]+$"))' "$bots" >/dev/null
for vm in $(jq -r '.[].vm' "$bots"); do
  [[ $(virsh domstate "magbot-$vm") == running ]]
  virsh qemu-agent-command "magbot-$vm" --timeout 10 '{"execute":"guest-ping"}' | jq -e '.return=={}' >/dev/null
done
