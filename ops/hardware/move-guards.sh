# shellcheck shell=bash
# Sourced after migrate-lib.sh. Never stop or restart a running trainer.
KLOCK=/etc/mag-stack/kern-hold
ULOCK=/etc/mag-stack/update-hold
KUNITS=(mag-lehrer.service mag-lehrer-update.service mag-lehrer-update.timer)
NUMA_FILE=/etc/systemd/system/mag-model@lena.service.d/20-cpu-numa.conf

# Verify the entire set before changing even one file, unit or network rule.
phase() {
  if (( $# )); then echo "$1" | atomic "$STATE/before/phase"
  else cat "$STATE/before/phase"; fi
}
guard_text() {
  printf '# MAG move\n[Unit]\nConditionPathExists=!%s\n' "$1"
  if [[ $1 == "$ULOCK" ]]; then printf 'ConditionPathExists=!%s\n' "$KLOCK"; fi
}
guard_file() {
  local file=$1
  [[ $(readlink -m "$file") == "$file" ]] || stop "Fremde Sperre: $file"
  [[ ! -e $file && ! -L $file ]] && return 0
  [[ -f $file && ! -L $file && -O $file && $(stat -c %h "$file") == 1 ]] &&
    cmp -s "$file" "$2" || stop "Fremde Sperre: $file"
}
check_guards() {
  local u marker
  if [[ -e $R$HOLD || -L $R$HOLD ]]; then
    guard_file "$R$HOLD" "$STATE/before/origin.sha256"
  fi
  for u in "${HELD[@]}"; do
    guard_file "$R$CONTROL/$u.d/$HOLD_DROPIN" <(guard_text "$HOLD")
  done
  for u in s23-watch.service s23-vision-model.service; do
    guard_file "$R/etc/systemd/user/$u.d/95-mag-move.conf" <(guard_text "$HOLD")
  done
  for marker in "$KLOCK" "$ULOCK"; do
    if [[ -e $R$marker || -L $R$marker ]]; then owned "$marker"; fi
  done
  for u in "${KUNITS[@]}"; do
    marker=$ULOCK
    if [[ $u == mag-lehrer.service ]]; then marker=$KLOCK; fi
    guard_file "$R$CONTROL/$u.d/95-mag-move.conf" <(guard_text "$marker")
  done
}
complete_hold() {
  [[ $(phase) == held ]] || return 0
  local u
  [[ -f $R$HOLD ]] || stop 'Sperre fehlt, hold --yes wiederholen'
  for u in "${HELD[@]}"; do
    [[ -f $R$CONTROL/$u.d/$HOLD_DROPIN ]] || stop 'Sperre fehlt'
  done
  for u in s23-watch.service s23-vision-model.service; do
    [[ -f $R/etc/systemd/user/$u.d/95-mag-move.conf ]] || stop 'Sperre fehlt'
  done
  if teacher_present; then
    owned "$KLOCK"
    owned "$ULOCK"
    for u in "${KUNITS[@]}"; do
      [[ -f $R$CONTROL/$u.d/95-mag-move.conf ]] || stop 'Sperre fehlt'
    done
  fi
}
apply_hold() {
  local u
  install -d "$R/etc/mag-stack"
  hold_marker
  for u in "${HELD[@]}"; do
    install -d "$R$CONTROL/$u.d"
    guard_text "$HOLD" | atomic "$R$CONTROL/$u.d/$HOLD_DROPIN"
  done
  vision_guard hold
  systemctl daemon-reload
}
condition() {
  install -d "$R$CONTROL/$1.d"
  guard_text "$2" | atomic "$R$CONTROL/$1.d/95-mag-move.conf"
}
unlock() {
  local marker=$1 u file
  owned "$marker"
  shift
  for u in "$@"; do
    file="$R$CONTROL/$u.d/95-mag-move.conf"
    if [[ -e $file || -L $file ]]; then
      [[ ! -L $file ]] && grep -qxF '# MAG move' "$file" && grep -qxF "ConditionPathExists=!$marker" "$file" || stop 'Fremde Sperre'
      rm -f "$file"
    fi
  done
  rm -f "$R$marker"
  systemctl daemon-reload
}

# guard only inhibits future starts. The operator decides when the job has finished.
teacher_present() {
  [[ -e $R/etc/systemd/system/mag-lehrer.service || -d $R/opt/kern-lehrer-dienst/build-hip || -e $R/var/lib/kern-lehrer/jobs/current.json || -e $STATE/before/teacher ]]
}
guard_kern() {
  local u
  teacher_present || return 0
  if systemctl is-active --quiet mag-lehrer-update.timer; then stop 'Update-Timer aktiv. Bewusst anhalten.'; fi
  kern_idle
  install -d "$R/etc/mag-stack"
  if [[ ! -e $STATE/guard.owner ]]; then
    for u in "$KLOCK" "$ULOCK" "$HOLD"; do [[ ! -e $R$u && ! -L $R$u ]] || stop 'Fremde Sperre'; done
    for u in "${KUNITS[@]}"; do [[ ! -e $R$CONTROL/$u.d/95-mag-move.conf ]] || stop 'Fremde Sperre'; done
    hw detect | jq --arg id "$(cat /proc/sys/kernel/random/uuid)" '.move=$id' | atomic "$STATE/guard.pending"
    atomic "$STATE/guard.owner" < "$STATE/guard.pending"
  fi
  for u in "$KLOCK" "$ULOCK"; do
    if [[ -e $R$u || -L $R$u ]]; then owned "$u"; else sha256sum < "$STATE/guard.owner" | atomic "$R$u"; fi
  done
  condition mag-lehrer.service "$KLOCK"
  for u in "${KUNITS[@]:1}"; do
    condition "$u" "$ULOCK"
  done
  systemctl daemon-reload
  if systemctl is-active --quiet mag-lehrer-update.timer; then stop 'Update-Timer aktiv'; fi
  kern_idle
}
owned() {
  [[ -f $STATE/guard.owner && -O $STATE/guard.owner && ! -L $STATE/guard.owner ]] || stop 'Fremde Sperre'
  [[ -f $R$1 ]] || stop "Sperre fehlt"
  guard_file "$R$1" <(sha256sum < "$STATE/guard.owner")
}
kern_idle() {
  ! training || stop 'ein Kern-Training läuft.'
  teacher_present || return 0
  local unit
  for unit in mag-lehrer-update.service mag-lehrer.service; do
    case "$(systemctl show "$unit" -p ActiveState --value)" in
      inactive|failed) ;;
      *) stop "$unit ist aktiv oder unbekannt. Lauf abwarten, Lehrer kontrolliert beenden." ;;
    esac
  done
}
teacher_mode() { if teacher_present; then echo yes; else echo no; fi; }
inventory() {
  python3 -I "$HERE/inventory.py" "$1" "$(teacher_mode)" "${2:-source}"
}
save_kern() {
  local dst=$1 src
  local -a paths=()
  kern_idle
  if teacher_present; then touch "$dst/teacher"; fi
  inventory "${R:-/}" > "$dst/recovery.sha256" || stop 'Kern-Stand prüfen'
  for src in /var/lib/kern-lehrer/jobs /opt/kern-lehrer-dienst/build-hip; do
    [[ -n $src && -d $R$src ]] || continue
    paths+=(".${src}")
  done
  install -d -m 0700 "$dst/recovery"
  if (( ${#paths[@]} )); then
    (cd "${R:-/}" && cp -a --parents --reflink=auto -- "${paths[@]}" "$dst/recovery/")
  fi
  python3 -I "$HERE/generation.py" "$dst" "$(teacher_mode)" create | atomic "$dst/generation.json"
  verify_kern "$dst"
}
verify_archive() {
  local dst=$1
  [[ -d $dst/recovery && ! -L $dst/recovery && -f $dst/recovery.sha256 && ! -L $dst/recovery.sha256 ]] || stop 'Kern-Kopie fehlt'
  python3 -I "$HERE/generation.py" "$dst" "$(teacher_mode)" || stop 'Kern-Kopie fehlt oder widersprüchlich'
  inventory "$dst/recovery" copy | cmp -s - "$dst/recovery.sha256" || stop 'Kern-Stand weicht von der Kopie ab'
  python3 -I "$HERE/check-kern.py" "$dst/recovery" --archive || stop 'Kern-Stand prüfen'
}
verify_kern() {
  verify_archive "$1"
  inventory "${R:-/}" | cmp -s - "$1/recovery.sha256" || stop 'Kern-Stand weicht von der Kopie ab'
  python3 -I "$HERE/check-kern.py" "${R:-/}" --archive || stop 'Kern-Stand prüfen'
}
generation() {
  GEN=$STATE/before
  if [[ -e $STATE/latest || -L $STATE/latest ]]; then
    [[ -f $STATE/latest && ! -L $STATE/latest ]] || stop "Kern-Generation fehlt"
    local name
    name=$(cat "$STATE/latest")
    [[ $name =~ ^return\.[[:alnum:]]+$ ]] || stop 'Ungültige Generation'
    GEN=$STATE/$name
  fi
}
# Snapshot the model unit's cpuset separately. units.py owns only system.control.
save_numa() {
  if [[ -e $R$NUMA_FILE ]]; then cp -a "$R$NUMA_FILE" "$1/numa.conf"; else touch "$1/no-numa"; fi
}
restore_numa() {
  if [[ -f $1/numa.conf ]]; then
    install -D -m 0644 "$1/numa.conf" "$R$NUMA_FILE"
  elif [[ -e $1/no-numa ]]; then rm -f "$R$NUMA_FILE"; fi
}

# Capture both services before hold. Stop the watcher before its model.
vision_guard() {
  local mode=$1 dir file u
  for u in s23-watch.service s23-vision-model.service; do
    dir=$R/etc/systemd/user/$u.d
    file=$dir/95-mag-move.conf
    if [[ -e $file || -L $file ]]; then
      [[ ! -L $file ]] && grep -qxF '# MAG move' "$file" || stop "$file existiert bereits"
    fi
    if [[ $mode == hold ]]; then
      install -d "$dir"
      guard_text "$HOLD" | atomic "$file"
    else
      rm -f "$file"
    fi
  done
  owner_ctl daemon-reload
  if [[ $mode == hold ]]; then
    for u in s23-watch.service s23-vision-model.service; do
      if owner_ctl is-active --quiet "$u"; then
        grep -Fxq "$u" "$STATE/before/user-active" || stop "$u neu aktiv"
        owner_ctl stop "$u"
        if owner_ctl is-active --quiet "$u"; then stop "$u noch aktiv"; fi
      fi
    done
  fi
}
