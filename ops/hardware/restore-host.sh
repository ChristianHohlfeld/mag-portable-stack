#!/usr/bin/env bash
# Verify all sources AND every target before stopping units or removing files.
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd)
r=${MAG_MIGRATE_ROOT:-}
if [[ -n $r ]]; then [[ $r != / && $(command -v systemctl) == "$r/bin/systemctl" ]]; fi
state=$r/var/lib/mag-hardware/before
python3 -I "$here/snapshot.py" pre-restore "${r:-/}" "$state"
if [[ -z $r ]]; then
  bash "$here/../network/lan.sh" --tools
  bash "$here/../network/lan.sh" --restore "$state"
  for u in mag-bambu.service mag-bambu-dhcp.service mag-hw-wacht.timer mag-absturz-bericht.timer; do
    if systemctl cat "$u" >/dev/null 2>&1; then systemctl disable --now "$u"; fi
  done
fi
while read -r f; do
  [[ $f == /etc/* || $f == /usr/local/lib/* ]]
  if [[ -z $r && $f == /etc/netplan/* ]]; then continue; fi
  if [[ -f $state/files$f ]]; then
    install -d "$(dirname "$r$f")"
    next=$(mktemp "$r$f.restore.XXXXXXXX")
    cp -aT "$state/files$f" "$next"
    mv -T "$next" "$r$f"
    cmp "$state/files$f" "$r$f"
  elif [[ -e $r$f ]]; then rm -- "$r$f"; fi
done < "$state/managed"
python3 -I "$here/snapshot.py" restored "${r:-/}" "$state"
if [[ -n $r ]]; then exit; fi
systemctl daemon-reload
udevadm control --reload
while read -r u enabled active; do
  if [[ $enabled == yes ]]; then systemctl enable "$u"; fi
  if [[ $active == yes ]]; then
    systemctl restart "$u"
    systemctl is-active --quiet "$u"
  fi
  if systemctl is-enabled --quiet "$u" 2>/dev/null; then [[ $enabled == yes ]]; else [[ $enabled == no ]]; fi
done < "$state/units"
