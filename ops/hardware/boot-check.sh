#!/usr/bin/env bash
# Ubuntu UEFI, default GRUB first normal entry (no saved/one-shot override).
set -euo pipefail
r=${MAG_MIGRATE_ROOT:-}
[[ -s $r/etc/fstab && -r $r/etc/fstab && ! -L $r/etc/fstab ]]
! grep -qE '^[[:space:]]*/dev/(sd|nvme|vd)' "$r/etc/fstab" || exit 1
for mount in / /boot/efi; do
  spec=$(awk -v m="$mount" '$1 !~ /^#/ && $2==m{print $1}' "$r/etc/fstab")
  [[ $spec =~ ^((PART)?UUID=|/dev/disk/by-(part)?uuid/)[a-zA-Z0-9-]+$ ]]
  if [[ -z $r ]]; then
    actual=$(findmnt -rn -M "$mount" -o SOURCE)
    if [[ $spec == /dev/* ]]; then expected=$spec; else expected=$(findfs "$spec"); fi
    [[ -b $actual && -b $expected && $expected -ef $actual ]]
  fi
done
python3 -I - "$r" <<'PY'
from pathlib import Path
import struct,sys
for name in ['BOOT/BOOTX64.EFI','ubuntu/grubx64.efi']:
    b=(Path(sys.argv[1] or '/')/'boot/efi/EFI'/name).read_bytes()
    pos=struct.unpack_from('<I',b,60)[0]
    if len(b)<4096 or b[:2]!=b'MZ' or b[pos:pos+6]!=b'PE\0\0d\x86' or struct.unpack_from('<H',b,pos+92)[0]!=10:
        sys.exit('EFI image invalid')
PY
cfg=$r/boot/grub/grub.cfg
image=$(awk '$1=="linux" {print $2;exit}' "$cfg")
init=$(awk '$1=="initrd" {print $NF;exit}' "$cfg")
k=${image##*vmlinuz-}
[[ $k =~ ^[0-9][a-zA-Z0-9.+-]*$ && ${init##*/} == initrd.img-"$k" && -s $r/boot/vmlinuz-$k && -s $r/boot/initrd.img-$k ]]
if [[ -z $r ]]; then
  [[ -d /sys/firmware/efi && -s /boot/efi/EFI/ubuntu/grub.cfg ]]
  grub-script-check "$cfg"
  grep -Eq '^GRUB_DEFAULT="?0"?$' /etc/default/grub
  envs=$(grub-editenv - list)
  [[ $envs != *next_entry=* ]]
  root=$(findmnt -rn -M / -o UUID)
  entry=$(awk '$1=="linux"{print;exit}' "$cfg")
  [[ -n $root && " $entry " == *" root=UUID=$root "* ]]
  listing=$(lsinitramfs "/boot/initrd.img-$k")
else listing=$(cat "$r/boot/initrd.img-$k"); fi
grep -qx 'CONFIG_SATA_AHCI=y' "$r/boot/config-$k" || grep -Eq "/$k/.*/ahci\.ko(\..+)?$" <<<"$listing"
grep -Eq 'kernel/x86/microcode/AuthenticAMD.bin|firmware/amd-ucode/microcode_amd_fam17h.bin' <<<"$listing"
