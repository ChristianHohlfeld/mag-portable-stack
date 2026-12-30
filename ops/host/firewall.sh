#!/usr/bin/env bash
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd)
if [[ $1 == install || $1 == stage ]]; then
  source "$here/../host.sh"
  uid=$(id -u "$MAG_OWNER")
else
  uid=$(cat /etc/mag-stack/local-owner.uid)
fi
[[ $uid =~ ^[1-9][0-9]*$ ]]
if [[ $1 == install || $1 == stage ]]; then
  printf '%s\n' "$uid" > /etc/mag-stack/local-owner.uid
  install -D -m 0755 "$0" /usr/local/lib/mag-stack/firewall.sh
  install -m 0644 "$here/s23-local.nft.in" /usr/local/lib/mag-stack/
  install -m 0644 "$here/system/mag-s23-local.service" /etc/systemd/system/
  for u in "user@$uid" s23-api s23-public s23-reconnect s23-native-udp s23-adb-watch mag-lehrer; do
    d=/etc/systemd/system/$u.service.d
    install -d "$d"
    printf '[Unit]\nRequires=mag-s23-local.service\nAfter=mag-s23-local.service\n[Service]\nExecStartPre=+/usr/local/lib/mag-stack/firewall.sh check\n' > "$d/75-mag-firewall.conf"
  done
  if systemctl cat nftables.service >/dev/null 2>&1; then
    install -d /etc/systemd/system/nftables.service.d
    printf '[Service]\nExecReload=/usr/local/lib/mag-stack/firewall.sh apply\nExecStartPost=/usr/local/lib/mag-stack/firewall.sh apply\n' > /etc/systemd/system/nftables.service.d/80-mag.conf
  fi
  systemctl daemon-reload
  systemctl enable mag-s23-local.service
  if [[ $1 == stage ]]; then exit 0; fi
  systemctl start mag-s23-local.service
  systemctl reload mag-s23-local.service
fi
# Canonicalize the expected rules in an isolated namespace, never by trusting
# a snapshot of the live table. Ignore counters, never rules or their order.
rules=$(mktemp)
trap 'rm -f "$rules"' EXIT
sed "s/@OWNER_UID@/$uid/g" "$here/s23-local.nft.in" > "$rules"
case $1 in
  apply) nft -c -f "$rules"; nft -f "$rules" ;;
  check|install) ;;
  *) exit 2 ;;
esac
expected=$(unshare --net -- sh -ec 'nft -f "$1"; nft -ns list table inet mag_s23' _ "$rules")
actual=$(nft -ns list table inet mag_s23)
[[ -n $expected && $expected == "$actual" ]] || { echo 'Local firewall differs' >&2; exit 1; }
