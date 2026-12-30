# shellcheck shell=bash
# Sourced after migrate-lib.sh. Never stop or restart a running trainer.
KLOCK=/etc/mag-stack/kern-hold
ULOCK=/etc/mag-stack/update-hold
KUNITS=(mag-lehrer.service mag-lehrer-update.service mag-lehrer-update.timer)
NUMA_FILE=/etc/systemd/system/mag-model@lena.service.d/20-cpu-numa.conf

condition() {
  local dir=$R$CONTROL/$1.d file=$R$CONTROL/$1.d/95-mag-move.conf
  install -d "$dir"
  if [[ -e $file || -L $file ]]; then
    [[ -f $file && ! -L $file ]] && grep -qxF '# MAG move' "$file" || stop 'Fremde Sperre'
    grep -qxF "ConditionPathExists=!$2" "$file" || stop "$file existiert bereits"; return; fi
  printf '# MAG move\n[Unit]\nConditionPathExists=!%s\n' "$2" | atomic "$file"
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
    hw detect | atomic "$STATE/guard.owner"
  fi
  for u in "$KLOCK" "$ULOCK"; do
    if [[ -e $R$u || -L $R$u ]]; then owned "$u"; else sha256sum < "$STATE/guard.owner" | atomic "$R$u"; fi
  done
  condition mag-lehrer.service "$KLOCK"
  for u in "${KUNITS[@]:1}"; do
    condition "$u" "$ULOCK"
    if ! grep -qxF "ConditionPathExists=!$KLOCK" "$R$CONTROL/$u.d/95-mag-move.conf"; then
      printf 'ConditionPathExists=!%s\n' "$KLOCK" >> "$R$CONTROL/$u.d/95-mag-move.conf"
    fi
  done
  systemctl daemon-reload
  if systemctl is-active --quiet mag-lehrer-update.timer; then stop 'Update-Timer aktiv'; fi
  kern_idle
}
owned() {
  [[ -f $STATE/guard.owner && ! -L $R$1 ]] && sha256sum < "$STATE/guard.owner" | cmp -s - "$R$1" || stop 'Fremde Sperre'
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
inventory() {
  local teacher=no
  if teacher_present; then teacher=yes; fi
  python3 -I "$HERE/inventory.py" "$1" "$teacher"
}
save_kern() {
  local dst=$1 src
  kern_idle
  if teacher_present; then touch "$dst/teacher"; fi
  inventory "${R:-/}" > "$dst/recovery.sha256" || stop 'Kern-Stand prüfen'
  for src in /var/lib/kern-lehrer/jobs /opt/kern-lehrer-dienst/build-hip; do
    [[ -d $R$src ]] || continue
    install -d -m 0700 "$dst/recovery$(dirname "$src")"
    cp -a --reflink=auto "$R$src" "$dst/recovery$src"
  done
  verify_kern "$dst"
}
verify_kern() {
  local dst=$1 side
  if ! teacher_present && [[ ! -d $dst/recovery && ! -s $dst/recovery.sha256 ]]; then return 0; fi
  [[ -d $dst/recovery && ! -L $dst/recovery && -s $dst/recovery.sha256 && ! -L $dst/recovery.sha256 ]] || stop 'Kern-Kopie fehlt'
  for side in "$dst/recovery" "${R:-/}"; do
    inventory "$side" | cmp -s - "$dst/recovery.sha256" || stop 'Kern-Stand weicht von der Kopie ab'
    python3 -I "$HERE/check-kern.py" "$side" || stop 'Kern-Stand prüfen'
  done
}
generation() {
  GEN=$STATE/before
  if [[ -e $STATE/latest ]]; then
    local name
    name=$(cat "$STATE/latest")
    [[ $name =~ ^return\.[[:alnum:]]+$ ]] || stop 'Ungültige Generation'
    GEN=$STATE/$name
  fi
}
vms() {
  local list
  list=$(virsh -q list "$@" --name) || return 1
  awk '/^magbot-[a-zA-Z0-9_-]+$/' <<<"$list"
}
quiet_vms() {
  local d left
  if [[ ! -e $STATE/vm-autostart ]]; then
    vms > "$STATE/vm-running"
    vms --all --autostart > "$STATE/vm-autostart.next"
    mv "$STATE/vm-autostart.next" "$STATE/vm-autostart"
  fi
  while read -r d; do [[ -z $d ]] || virsh autostart "$d" --disable; done < "$STATE/vm-autostart"
  left=$(vms)
  for d in $left; do virsh shutdown "$d" >/dev/null; done
  for _ in $(seq 1 60); do left=$(vms); [[ -n $left ]] || break; sleep "${MAG_MIGRATE_WAIT:-2}"; done
  [[ -z $left ]] || stop "VMs laufen noch: $left (virsh shutdown wiederholen)"
  left=$(vms --all --with-managed-save)
  [[ -z $left ]] || stop "eingefrorene VM-Zustände: $left (auf dem ursprünglichen Prozessor starten und sauber herunterfahren)"
}
restore_vm_boot() {
  local d
  [[ -e $STATE/vm-autostart ]] || return 0
  while read -r d; do [[ -z $d ]] || virsh autostart "$d"; done < "$STATE/vm-autostart"
  vms --all --autostart | sort | cmp - <(sort "$STATE/vm-autostart") || stop 'VM-Autostarts abweichend'
  while read -r d; do
    [[ -n $d ]] || continue
    if ! vms | grep -Fxq "$d"; then virsh start "$d"; fi
    vms | grep -Fxq "$d" || stop 'VM nicht gestartet'
  done < "$STATE/vm-running"
  rm -f "$STATE/vm-autostart"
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

remove_netplan() {
  if [[ -f $R$NETPLAN ]] && grep -q '^# ops/hardware/migrate.sh hold:' "$R$NETPLAN"; then
    rm -f "$R$NETPLAN"
  fi
}

# A user service can come back with linger or on the owner's next login.
# Avoid changing its enabled state. Never kill a user job.
vision_guard() {
  local mode=$1 dir=$R/etc/systemd/user/s23-vision-model.service.d
  local file=$dir/95-mag-move.conf
  [[ -z $R ]] || return 0
  source "$REPO/ops/host.sh"
  local uid
  uid=$(id -u "$MAG_OWNER")
  local -a manager=(sudo -u "$MAG_OWNER" -H env "XDG_RUNTIME_DIR=/run/user/$uid" systemctl --user)
  if [[ $mode == hold ]]; then
    install -d "$dir"
    [[ ! -e $file ]] || grep -qxF '# MAG move' "$file" || stop "$file existiert bereits"
    printf '# MAG move\n[Unit]\nConditionPathExists=!%s\n' "$HOLD" > "$file"
  elif [[ -f $file ]] && grep -qxF '# MAG move' "$file"; then
    rm -f "$file"
  fi
  if [[ -S /run/user/$uid/bus ]]; then
    "${manager[@]}" daemon-reload
    if [[ $mode == hold ]] && "${manager[@]}" is-active --quiet s23-vision-model.service; then
      stop 's23-vision-model aktiv. Als Eigentümer kontrolliert stoppen, hold wiederholen.'
    fi
  fi
}
