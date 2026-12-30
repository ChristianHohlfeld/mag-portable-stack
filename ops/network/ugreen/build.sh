#!/usr/bin/env bash
# UGREEN AX900 V1.1. No redistribution of the vendor sources or firmware.
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
url=https://download.lulian.cn/2026-drive/UGREEN_AIC-AX900_LinuxDriver_V1.1.zip
if [[ -f /var/cache/mag/ugreen.zip ]]; then cp /var/cache/mag/ugreen.zip driver.zip
else curl --proto '=https' --proto-redir '=https' -fLsS --retry 3 "$url" -o driver.zip; fi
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
  if [[ -e $f ]]; then cmp "fw/aic8800D80/$name" "$f"
  else install -D -m 0644 "fw/aic8800D80/$name" "$f"; fi
done < "$here/firmware.sha256"
dkms install -m mag-bambu-aic8800 -v 1.0.0 -k "$(uname -r)"
