#!/usr/bin/env bash
# Optional fixed address after DHCP. Run only on a console with the existing
# machine disconnected. netplan try asks for interactive confirmation.
set -euo pipefail
[[ $EUID == 0 && -t 0 && ${1:-} == --console ]] || exit 2
dev=$(ip -j -4 route show default | jq -er 'map(.dev)|unique|select(length==1)|.[0]|select(test("^en[a-zA-Z0-9_.-]+$"))')
[[ -e /sys/class/net/$dev/device ]]
if ip -4 -o addr show dev "$dev" | grep -F ' 192.168.0.65/24 ' >/dev/null; then exit 0; fi
arping -D -c 3 -I "$dev" 192.168.0.65
file=/etc/netplan/95-mag-lan.yaml
[[ ! -e $file && ! -L $file ]]
trap 'rm -f "$file"; netplan generate' EXIT
umask 077
cat > "$file" <<EOF
network:
  version: 2
  ethernets:
    $dev:
      dhcp4: false
      addresses: [192.168.0.65/24]
      routes:
        - {to: default, via: 192.168.0.1}
      nameservers: {addresses: [192.168.0.1, 1.1.1.1]}
EOF
netplan try --timeout 120
ip -4 -o addr show dev "$dev" | grep -F ' 192.168.0.65/24 ' >/dev/null
trap - EXIT
