#!/usr/bin/env bash
# Fresh host, wired uplink. Do not edit the live installation's AP or routes.
set -euo pipefail
[[ $EUID == 0 ]] || exit 1
here=$(cd -- "$(dirname -- "$0")" && pwd)
check() { python3 -I /usr/local/lib/mag-network/bambu.py check; }
firmware() { (cd /lib/firmware/aic8800D80 && sha256sum --strict -c "$here/ugreen/firmware.sha256"); }
modules() {
  modinfo aic_load_fw >/dev/null && [[ $(modinfo -F version aic8800_fdrv) == 6.4.3.0 ]] && firmware
}
if [[ ${1:-} == accept ]]; then
  modules
  systemctl is-active --quiet mag-bambu-dhcp.service
  cmp "$here/bambu.json" /etc/mag-stack/bambu.json
  python3 -I "$here/bambu.py" accept
  exit
fi
if [[ ${1:-} == check ]]; then check; exit; fi
[[ ! -e /run/mag-lehrer-exclusive.json && ! -e /etc/mag-stack/hardware-hold ]] || exit 75
if systemctl is-active --quiet hostapd; then echo 'Existing hostapd. Refusing to replace it.' >&2; exit 1; fi
kernel=$(uname -r)
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
  "linux-headers-$kernel" dkms iw hostapd dnsmasq-base usbutils usb-modeswitch iputils-arping iputils-ping python3 patch wireless-regdb netplan.io python3-yaml
bash "$here/../install/kern.sh" source
src=/var/lib/mag-install/kern-source/kern/tools/mag-schutz/wext-guard
guard=mag-wext-guard
ver=1.0.0
install -d /usr/src/$guard-$ver
for f in Makefile mag_wext_guard.c dkms.conf; do install -m 0644 "$src/$f" /usr/src/$guard-$ver/; done
printf 'mag_wext_guard\n' > /etc/modules-load.d/mag-wext-guard.conf
printf 'softdep aic8800_fdrv pre: mag_wext_guard\n' > /etc/modprobe.d/mag-wext-guard.conf
if ! dkms status -m "$guard" -v "$ver" -k "$kernel" | grep -F installed >/dev/null; then
  dkms install -m "$guard" -v "$ver" -k "$kernel"
fi
modprobe mag_wext_guard
if ! modules >/dev/null 2>&1; then
  bash "$here/ugreen/build.sh"
fi
[[ $(modinfo -F version aic8800_fdrv) == 6.4.3.0 ]] || { echo 'Check UGREEN version'; exit 1; }
(cd /lib/firmware/aic8800D80 && sha256sum --strict -c "$here/ugreen/firmware.sha256")
bash "$here/stage.sh"
udevadm control --reload
for id in 5721 5723 5724; do
  udevadm trigger --action=add --subsystem-match=usb --attr-match=idVendor=a69c --attr-match=idProduct="$id"
done
modprobe aic_load_fw
modprobe aic8800_fdrv
udevadm settle
# A NetworkManager hotspot that was set up on this adapter by hand gives way:
# hostapd and NetworkManager cannot both hold the interface. Its connection
# profile stays where it is; only the adapter leaves NetworkManager, now and
# at every boot (99-mag-bambu-ap.rules). Nothing else NetworkManager manages is touched.
# The udev rule marks the adapter for it (NM_UNMANAGED).
if systemctl is-active --quiet NetworkManager.service; then
  for dev in /sys/class/net/*; do
    for driver in "$dev"/device/driver "$dev"/device/*:*/driver; do
      [[ $(basename "$(readlink -f "$driver/module")") == aic8800_fdrv ]] || continue
      udevadm trigger --action=change "$dev"
      udevadm settle
      nmcli device set "${dev##*/}" managed no
      break
    done
  done
fi
systemctl restart mag-bambu.service
for _ in $(seq 1 30); do
  if check && systemctl is-active --quiet mag-bambu-dhcp.service; then exit 0; fi
  sleep 2
done
echo 'AP or DHCP failed. Inspect mag-bambu and mag-bambu-dhcp.' >&2
exit 1
