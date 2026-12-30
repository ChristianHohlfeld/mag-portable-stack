#!/usr/bin/env bash
# Stage at hold on Intel (no live switch), or install on a clean server.
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd)
install -d /etc/mag-stack /etc/udev/rules.d
cfg=/etc/mag-stack
if [[ ${1:-} == move ]]; then
  old=/etc/mag-bambu
  [[ -f /etc/systemd/system/mag-bambu-ap.service ]] || exit 0
  for f in wifi-password dnsmasq.conf mac; do [[ -s $old/$f && ! -L $old/$f ]]; done
  [[ $(stat -c '%u:%a' "$old/wifi-password") == 0:600 ]]
  if [[ ! -s $cfg/printer.mac ]]; then
    printer=$(sed -nE 's/^dhcp-host=(([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}),192\.168\.237\.10(,.*)?$/\1/p' "$old/dnsmasq.conf")
    [[ -n $printer && $printer != *$'\n'* ]] || { echo "Check $cfg/printer.mac"; exit 1; }
    (umask 077; printf '%s\n' "$printer" > "$cfg/printer.mac")
  fi
  install -d /etc/systemd/system/{mag-bambu-ap,mag-bambu}.service.d
  printf '[Unit]\nConditionPathExists=!/etc/mag-stack/bambu.json\n' > /etc/systemd/system/mag-bambu-ap.service.d/90-portable.conf
  printf '[Service]\nLoadCredential=\nLoadCredential=psk:/etc/mag-bambu/wifi-password\n' > /etc/systemd/system/mag-bambu.service.d/90-local.conf
fi
install -D -m 0755 "$here/bambu.py" /usr/local/lib/mag-network/bambu.py
install -m 0644 "$here"/mag-bambu*.service /etc/systemd/system/
[[ -e $cfg/bambu.json ]] || install -m 0644 "$here/bambu.json" "$cfg/"
for rule in "$here"/*.rules; do
  dest=/etc/udev/rules.d/${rule##*/}
  if [[ -e $dest ]] && ! cmp -s "$rule" "$dest"; then
    [[ ${1:-} == move && -f /var/lib/mag-hardware/before/files$dest ]] || exit 1
  fi
  install -m 0644 "$rule" "$dest"
done
systemctl daemon-reload
systemctl enable mag-bambu.service
