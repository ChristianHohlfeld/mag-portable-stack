#!/usr/bin/env bash
# Stage at hold on Intel (no live switch), or install on a clean server.
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd)
r="" dst=""
if [[ ${1:-} == move ]]; then
  r=${MAG_MIGRATE_ROOT:-}
  dst=${2:?offline destination required}
fi
install -d "$dst/etc/mag-stack" "$dst/etc/udev/rules.d" "$dst/etc/systemd/system"
cfg=$dst/etc/mag-stack
if [[ -n $dst ]]; then
  old=$r/etc/mag-bambu
  bash "$here/inputs.sh"
  if [[ ! -s $r/etc/mag-stack/printer.mac ]]; then
    printer=$(sed -nE 's/^dhcp-host=(([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}),192\.168\.237\.10(,.*)?$/\1/p' "$old/dnsmasq.conf")
    [[ -n $printer && $printer != *$'\n'* ]] || { echo "Check $cfg/printer.mac"; exit 1; }
    (umask 077; printf '%s\n' "$printer" > "$cfg/printer.mac")
  fi
  install -d "$dst/etc/systemd/system"/{mag-bambu-ap,mag-bambu}.service.d
  printf '[Unit]\nConditionPathExists=!/etc/mag-stack/bambu.json\n' > "$dst/etc/systemd/system/mag-bambu-ap.service.d/90-portable.conf"
  if [[ -s $old/wifi-password ]]; then printf '[Service]\nLoadCredential=\nLoadCredential=psk:/etc/mag-bambu/wifi-password\n' > "$dst/etc/systemd/system/mag-bambu.service.d/90-local.conf"; fi
fi
install -D -m 0755 "$here/bambu.py" "$dst/usr/local/lib/mag-network/bambu.py"
install -m 0644 "$here"/mag-bambu*.service "$dst/etc/systemd/system/"
[[ -e $r/etc/mag-stack/bambu.json ]] || install -m 0644 "$here/bambu.json" "$cfg/"
for rule in "$here"/*.rules; do
  dest=$dst/etc/udev/rules.d/${rule##*/}
  [[ ! -e $dest ]] || cmp -s "$rule" "$dest"
  install -m 0644 "$rule" "$dest"
done
[[ -z $dst ]] || exit 0
systemctl daemon-reload
systemctl enable mag-bambu.service
