#!/usr/bin/env bash
# Restore only move-managed files. Keep the saved generation until verification.
set -euo pipefail
state=/var/lib/mag-hardware/before
[[ -s $state/managed && -s $state/units ]]
for u in mag-bambu.service mag-bambu-dhcp.service mag-hw-wacht.timer mag-absturz-bericht.timer; do
  if systemctl cat "$u" >/dev/null 2>&1; then systemctl disable --now "$u"; fi
done
while read -r f; do
  [[ $f == /etc/* || $f == /usr/local/lib/* ]]
  if [[ -f $state/files$f ]]; then
    install -d "$(dirname "$f")"
    cp -aT "$state/files$f" "$f.next"
    mv -T "$f.next" "$f"
    cmp "$state/files$f" "$f"
  else rm -f "$f"; fi
done < "$state/managed"
systemctl daemon-reload
udevadm control --reload
while read -r u enabled active; do
  if [[ $enabled == yes ]]; then systemctl enable "$u"; fi
  if [[ $active == yes ]]; then
    systemctl restart "$u"
    systemctl is-active --quiet "$u"
  fi
done < "$state/units"
netplan generate
ip -j -4 route show default | jq -e 'length==1' >/dev/null
getent ahostsv4 github.com >/dev/null
