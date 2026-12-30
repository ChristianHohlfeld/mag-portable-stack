#!/usr/bin/env bash
# UGREEN AX900 V1.1. No redistribution of the vendor sources or firmware.
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
url=https://download.lulian.cn/2026-drive/UGREEN_AIC-AX900_LinuxDriver_V1.1.zip
if [[ -f /var/cache/mag/ugreen.zip ]]; then cp /var/cache/mag/ugreen.zip driver.zip
elif [[ -n ${MAG_UGREEN_URL:-} ]]; then
  curl --proto '=https' --proto-redir '=https' -fLsS --retry 3 "$MAG_UGREEN_URL" -o driver.zip
else curl --referer https://www.lulian.cn/download/462.html --proto '=https' --proto-redir '=https' -fLsS --retry 3 "$url" -o driver.zip; fi
echo '85d3e0d62d82f874ad3aa3fe12061658aeca570adfeccff526c055a5e6218bd6  driver.zip' | sha256sum -c -
# The pinned ZIP also contains a binary installer and localized PDFs.
# Extract only the two source trees, independent of the host locale.
python3 -I - <<'ZIP'
from zipfile import ZipFile
with ZipFile('driver.zip') as archive:
    for member in archive.infolist():
        if member.filename.startswith(('aic8800_linux_driver/drivers/', 'aic8800_linux_driver/fw/aic8800D80/')):
            archive.extract(member, 'unpack')
ZIP
cd unpack/aic8800_linux_driver
[[ -z $(find drivers fw -type l -print -quit) ]]
(cd fw/aic8800D80 && sha256sum --strict -c "$here/firmware.sha256")
patch -p1 --batch --fuzz=0 < "$here/monitor.patch"
target=/usr/src/mag-bambu-aic8800-1.0.0
if [[ ! -e $target ]]; then
  install -d "$target"
  cp -R drivers "$target/"
  install -m 0644 "$here/dkms.conf" "$target/"
fi
diff -qr drivers "$target/drivers"
cmp "$here/dkms.conf" "$target/dkms.conf"
while read -r sum name; do
  f=/lib/firmware/aic8800D80/$name
  [[ ! -L $f ]]
  if [[ -e $f ]] && ! cmp -s "fw/aic8800D80/$name" "$f"; then
    [[ ${MAG_REPAIR_FIRMWARE:-} == yes ]] || { echo 'Firmware differs. Review and set MAG_REPAIR_FIRMWARE=yes'; exit 1; }
    cp -p --no-clobber "$f" "$f.before-mag"
  fi
  install -D -m 0644 "fw/aic8800D80/$name" "$f.next"
  mv -T "$f.next" "$f"
done < "$here/firmware.sha256"
dkms install --force -m mag-bambu-aic8800 -v 1.0.0 -k "${MAG_DKMS_KERNEL:-$(uname -r)}"
