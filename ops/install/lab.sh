#!/usr/bin/env bash
# Isolated test of the base release on the spare NVMe. Never provision MAG.
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd)
refuse() { echo "Testrechner: $1" >&2; exit 1; }
safe() {
  [[ $(hostname -s) == mag-lab ]] || refuse 'nur auf mag-lab'
  local ips unit rootdev
  rootdev=$(findmnt -rn -M / -o SOURCE)
  lsblk -srno KNAME "$rootdev" | grep -Ex 'nvme[0-9]+n[0-9]+' >/dev/null || refuse 'Root liegt nicht auf NVMe'
  ips=$(ip -o -4 addr show)
  [[ $ips != *' 192.168.0.65/'* ]] || refuse 'Produktivadresse'
  for file in /etc/netplan/{95-mag-lan,90-mag-any-port}.yaml /var/lib/kern-lehrer /etc/mag-stack/bambu.json \
      /var/lib/tailscale/tailscaled.state /etc/credstore/tailscale.authkey /var/lib/mag-hardware/before; do
    [[ ! -e $file && ! -L $file ]] || refuse "Produktivdatei: $file"
  done
  systemctl list-units --no-pager >/dev/null
  for unit in tailscaled.service hostapd.service mag-bambu{,-ap,-dhcp}.service mag-lehrer.service \
      mag-lehrer-update.timer mag-stack-check.timer; do
    if systemctl is-active --quiet "$unit" || systemctl is-enabled --quiet "$unit" 2>/dev/null; then
      refuse "$unit aktiv oder aktiviert"
    fi
  done
}
[[ $EUID == 0 ]] || refuse 'sudo erforderlich'
safe
case ${1:-} in
  install) bash "$here/run.sh" --probe ;;
  check)
    [[ $(cat /var/lib/mag-install/profile) == probe ]]
    bash "$here/run.sh" --probe --only check ;;
  *) exit 2 ;;
esac
safe
[[ -c /dev/kvm ]]
virsh -c qemu:///system list --all
echo 'mag-lab: Basisdienste geprüft, KVM-Gerät und libvirt vorhanden. Kein Produktionstest.'
