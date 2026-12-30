#!/usr/bin/env bash
# Fresh host, wired uplink. Do not edit the live installation's AP or routes.
set -euo pipefail
[[ $EUID == 0 ]] || exit 1
here=$(cd -- "$(dirname -- "$0")" && pwd)
check() { python3 -I /usr/local/lib/mag-network/bambu.py check; }
if [[ ${1:-} == check ]]; then check; exit; fi
[[ ! -e /run/mag-lehrer-exclusive.json && ! -e /etc/mag-stack/hardware-hold ]] || exit 75
if systemctl is-active --quiet hostapd; then echo 'Existing hostapd. Refusing to replace it.' >&2; exit 1; fi
kernel=$(uname -r)
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
  "linux-headers-$kernel" dkms iw hostapd dnsmasq-base usbutils eject wireless-regdb netplan.io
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
if ! modinfo aic8800_fdrv >/dev/null 2>&1; then
  # The pinned packaging carries firmware for D80 only.
  lsusb | grep -Ei 'ID (a69c:(8d80|8d81|8d40)) ' >/dev/null || {
    echo 'Expected a D80 USB adapter. Verify USB ID and firmware before provisioning.' >&2; exit 1; }
  rev=59d946f59354094be7baa45e63d12bbbf2df8962
  scratch=$(mktemp -d)
  trap 'rm -rf "$scratch"' EXIT
  (
    cd "$scratch"
    git init -q driver
    git -C driver fetch --depth=1 --no-tags https://github.com/ronnyf/AIC8800-Linux-Driver.git "$rev"
    git -C driver checkout -q --detach "$rev"
    sh driver/scripts/build-deb.sh "$PWD/driver" 6.4.3.4-1 6.4.3.4
    dpkg -i ./aic8800-fdrv-dkms_6.4.3.4-1_all.deb
  )
fi
modprobe aic_load_fw
modprobe aic8800_fdrv
udevadm settle
install -D -m 0755 "$here/bambu.py" /usr/local/lib/mag-network/bambu.py
[[ -e /etc/mag-stack/bambu.json ]] || install -m 0644 "$here/bambu.json" /etc/mag-stack/
install -m 0644 "$here"/mag-bambu*.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now mag-bambu.service
for _ in $(seq 1 30); do
  if check && systemctl is-active --quiet mag-bambu-dhcp.service; then exit 0; fi
  sleep 2
done
echo 'AP or DHCP failed. Inspect mag-bambu and mag-bambu-dhcp.' >&2
exit 1
