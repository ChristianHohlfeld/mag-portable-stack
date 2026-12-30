#!/usr/bin/env bash
# Console only. A matching lease is not proof of persistent configuration.
set -euo pipefail
[[ $EUID == 0 && -t 0 && ${1:-} == --console ]] || exit 2
route() { ip -j -4 route show default | jq -er 'select(length==1)|.[0]|select(.dev|test("^en[a-zA-Z0-9_.-]+$"))|[.dev,.gateway]|join(" ")'; }
original=$(route)
dev=${original%% *}
[[ -e /sys/class/net/$dev/device ]]
check() {
  [[ $(route) == "$1" ]] && ping -c 1 -W 3 -I "$dev" "${1#* }" >/dev/null &&
    getent ahostsv4 github.com >/dev/null &&
    curl --noproxy '*' -fsS --max-time 10 -o /dev/null https://github.com/
}
check "$original"
file=/etc/netplan/95-mag-lan.yaml
umask 077
next=$(mktemp /etc/netplan/.lan.XXXXXXXX)
trap 'rm -f "$next"' EXIT
cat > "$next" <<YAML
network:
  version: 2
  ethernets:
    $dev:
      dhcp4: false
      addresses: [192.168.0.65/24]
      routes:
        - {to: default, via: 192.168.0.1}
      nameservers: {addresses: [192.168.0.1, 1.1.1.1]}
YAML
rollback() {
  trap - EXIT
  rm -f "$file"
  netplan generate && netplan apply && check "$original" || { echo 'Rückweg fehlgeschlagen, Konsole verwenden' >&2; exit 3; }
  exit 1
}
if [[ -e $file || -L $file ]]; then
  [[ ! -L $file ]] && cmp "$file" "$next" || exit 1
else
  if ! ip -4 -o addr show dev "$dev" | grep -F ' 192.168.0.65/24 ' >/dev/null; then arping -D -c 3 -I "$dev" 192.168.0.65; fi
  mv "$next" "$file"
  trap rollback EXIT
  netplan try --timeout 120
fi
netplan generate
netplan get "ethernets.$dev.dhcp4" | grep -x false >/dev/null
ip -4 -o addr show dev "$dev" | grep -F ' 192.168.0.65/24 ' >/dev/null
check "$dev 192.168.0.1"
rm -f "$next"
trap - EXIT
