#!/usr/bin/env bash
# The monitoring service reads hardware. During a move, only stage files for boot.
set -euo pipefail
dst=
if [[ ${1:-} == move ]]; then
  dst=${2:?offline destination required}
  install -d "$dst/etc/modules-load.d" "$dst/etc/systemd/system"
else
  [[ $EUID == 0 && ! -e /run/mag-lehrer-exclusive.json ]] || exit 75
fi
here=$(cd -- "$(dirname -- "$0")" && pwd)
install -D -m 0755 "$here/monitor/mag-hw-wacht.py" "$dst/usr/local/lib/mag-hw-wacht/mag-hw-wacht.py"
install -m 0644 "$here"/monitor/*.{timer,service} "$dst/etc/systemd/system/"
printf 'ipmi_si\nipmi_devintf\n' > "$dst/etc/modules-load.d/hw-sensors.conf"
[[ -z $dst ]] || exit 0
# coretemp/k10temp are auto-loaded by CPU modalias. Avoid forcing Intel modules.
systemctl daemon-reload
systemctl enable mag-hw-wacht.timer mag-absturz-bericht.timer
if [[ ${1:-} == fresh ]]; then
  modprobe k10temp
  modprobe ipmi_si
  modprobe ipmi_devintf
  systemctl start mag-hw-wacht.timer mag-absturz-bericht.timer
fi
