#!/usr/bin/env bash
# Back, without touching data. Root; can be run again.
#
#   rollback.sh last            the configuration before the last "configure"
#                               (another backend or context, same hardware)
#   rollback.sh old --yes       to the old hardware: plan, drop-ins and cards are
#                               forgotten, the old manifest, launcher binary and
#                               NVIDIA packages come back
#
# "old" works on either side: on the new board before it is taken out (then
# everything that computes stays held until migrate.sh release on the old one),
# or on the old board after the disk is back. Chats, VMs, models, jobs and
# Kern's data are never changed; they are in the backup if a disk is lost
# (ops/backup/system-restore.sh), and nowhere else after "backup --local-only".
set -euo pipefail
HERE=$(cd -- "$(dirname -- "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)
REPO=$(cd -- "$HERE/../.." && pwd)
# shellcheck source=migrate-lib.sh
source "$HERE/migrate-lib.sh"
lock
mag_job_lock "$R"

last() {
  local from; from=$(ls -1d "$STATE"/configs/* 2>/dev/null | tail -1 || :)
  [[ -n $from ]] || stop 'es gibt keinen früheren Stand.'
  identify
  snapshot check-config "$from"
  if ! on_new_hardware; then stop "rollback.sh old erforderlich"; fi
  if on_new_hardware && [[ ! -e $from/hardware.json ]]; then stop 'davor gab es keinen Plan für diese Hardware: migrate.sh configure --backend cpu, oder rollback.sh old.'; fi
  ! training || stop 'ein Kern-Training läuft.'
  invalidate start
  if on_new_hardware; then runtime_proof; fi
  put_config "$from"
  if on_new_hardware; then
    check_live
    fingerprint | atomic "$STATE/plan.sha256"
  fi
  start_all
  if on_new_hardware; then required_services; fi
  done_ start
  mv "$from" "$STATE/restored.$(date +%s%N)"
  echo "Zurück auf den Stand $(basename "$from")."
}

old() {
  local before="$STATE/before"
  [[ -e $before/hardware.json ]] || stop 'es gibt keinen Stand von vor dem Umbau (migrate.sh backup lief nie).'
  ! training || stop 'ein Kern-Training läuft.'
  ! idol_busy || stop 'Idol rechnet oder hat Wartende.'
  [[ ${1:-} == --yes ]] || stop 'das vergisst den Hardware-Plan. Mit --yes bestätigen.'
  identify
  snapshot pre-restore
  if [[ -z $R ]]; then bash "$REPO/ops/network/lan.sh" --tools; fi
  guard_kern
  if teacher_present; then
    local next
    next=$(mktemp -d "$STATE/return.XXXXXXXX")
    save_kern "$next"
    basename "$next" | atomic "$STATE/latest"
    rm -f "$STATE/kern-permit"
  fi
  local away=0 u
  if on_new_hardware; then
    away=1
    install -d "$R/etc/mag-stack"
    hold_marker
    for u in "${HELD[@]}"; do
      install -d "$R$CONTROL/$u.d"
      if [[ -e $R$CONTROL/$u.d/$HOLD_DROPIN ]]; then
        grep -Eq '^# ops/hardware/(migrate.sh hold|rollback.sh)$' "$R$CONTROL/$u.d/$HOLD_DROPIN" || stop 'Fremde Sperre'
      fi
      printf '# ops/hardware/rollback.sh\n[Unit]\nConditionPathExists=!%s\n' "$HOLD" > "$R$CONTROL/$u.d/$HOLD_DROPIN"
    done
    systemctl daemon-reload
  fi
  if (( away )); then vision_guard hold; fi
  for u in "${HELD[@]}"; do systemctl stop "$u"; done
  quiet_vms
  local was; was=$(mktemp -d)
  cp "$before/files$LIB/models.json" "$was/models.json"
  if [[ -e $before/files/etc/mag-stack/hardware.json ]]; then cp "$before"/files/etc/mag-stack/hardware.{json,env} "$was/"; fi
  restore_numa "$before"
  put_config "$was"
  rm -rf "$was"
  if [[ -x $before/runtime-bin/llama-server ]]; then
    local bin; bin=$(runtime_bin)
    rm -rf "$bin.next"; cp -a "$before/runtime-bin" "$bin.next"
    rm -rf "$bin.new-hardware"; [[ ! -e $bin ]] || mv "$bin" "$bin.new-hardware"
    mv "$bin.next" "$bin"
  fi
  packages "$before"
  atomic "$STATE/returned" < "$before/manifest.json"
  old_config
  undone preflight; undone drivers; undone runtime; undone configure; undone start; undone accept
  if (( away )); then
    echo 'Der alte Stand liegt bereit. Modell und Idol bleiben aus, bis die SSD wieder im alten Rechner steckt:'
    echo 'herunterfahren, zurückbauen, dann migrate.sh release.'
  else
    restore_host
    drop_hold
    start_all
    echo 'Der Rechner läuft wieder wie vor dem Umbau.'
  fi
}

# The NVIDIA packages as they were; only when they differ.
packages() {
  local now want=() remove=() p
  now=$(dpkg-query -W -f '${db:Status-Abbrev} ${Package}\n' | awk '$1 == "ii" {print $2}' | grep -E "$NV_PACKAGES" || :)
  while read -r p; do [[ -z $p ]] || grep -qxF "$p" <<<"$now" || want+=("$p"); done < "$1/nvidia-packages.txt"
  for p in $now; do grep -qxF "$p" "$1/nvidia-packages.txt" || remove+=("$p-"); done
  (( ${#want[@]} + ${#remove[@]} )) || return 0
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${want[@]}" "${remove[@]}" || stop 'NVIDIA-Pakete nicht wiederhergestellt'
  local all
  all=$(dpkg-query -W -f '${db:Status-Abbrev} ${Package}\n')
  awk '$1=="ii" {print $2}' <<<"$all" | awk -v re="$NV_PACKAGES" '$0~re' | sort | cmp - <(sort "$1/nvidia-packages.txt") || stop 'NVIDIA-Bestand'

}

case ${1:-} in
  last) last ;;
  old) old "${2:-}" ;;
  *) sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
