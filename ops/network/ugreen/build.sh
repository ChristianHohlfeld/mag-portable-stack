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
mkdir unpack
bsdtar --no-same-owner -xf driver.zip -C unpack
# Some vendor releases wrap the source tree in another archive.
for pass in 1 2; do
  find unpack -type f -path '*/drivers/aic8800/Makefile' -print -quit | grep . >/dev/null && break
  while IFS= read -r -d '' archive; do
    dest=$(mktemp -d unpack/inner.XXXXX)
    bsdtar --no-same-owner -xf "$archive" -C "$dest"
  done < <(find unpack -type f \( -iname '*.zip' -o -iname '*.tar*' -o -iname '*.tgz' -o -iname '*.7z' \) -print0)
done
mapfile -d '' -t found < <(find unpack -type f -path '*/drivers/aic8800/Makefile' -print0)
[[ ${#found[@]} == 1 ]] || { echo 'Unexpected UGREEN layout'; exit 1; }
cd "${found[0]%/drivers/aic8800/Makefile}"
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
