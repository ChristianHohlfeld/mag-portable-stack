# Sourced by migrate.sh and rollback.sh (HERE and REPO are set).
# shellcheck shell=bash disable=SC2034
R=${MAG_MIGRATE_ROOT:-}
LIB=/usr/local/lib/mag-models
CONTROL=/etc/systemd/system.control
HOLD=/etc/mag-stack/hardware-hold
HOLD_DROPIN=10-mag-hold.conf
NETPLAN=/etc/netplan/90-mag-any-port.yaml
# Keep management reachable while the room, tuning and compute units are held.
HELD=(mag-120.service mag-cpu-tune.service mag-modeld.service mag-model@lena.service mag-idol.service mag-h3d.service)
NV_HEADLESS=nvidia-headless-no-dkms-580
NV_PACKAGES='^(lib)?nvidia-.*-[0-9]{3}(-|$)|^libnvidia-.*-[0-9]{3}$|^linux-(modules|objects|signatures)-nvidia-|^xserver-xorg-video-nvidia-'
STATE=$R/var/lib/mag-hardware

stop() { echo "Angehalten: $*" >&2; exit 3; }
if [[ -n $R ]]; then
  # A made-up host: never the real tools of this one.
  [[ $R == /* && $R != / && $(command -v systemctl) == "$R/bin/systemctl" && $(command -v apt-get) == "$R/bin/apt-get" ]] ||
    stop 'MAG_MIGRATE_ROOT ohne eigene Attrappen in bin/'
  export MAG_HW_ROOT=$R MAG_HARDWARE_ENV=$R/etc/mag-stack/hardware.env MAG_HARDWARE_PLAN=$R/etc/mag-stack/hardware.json
else
  [[ $EUID == 0 ]] || stop 'nur als root (sudo).'
fi
install -d -m 0755 "$STATE" "$STATE/done"

source "$HERE/move-guards.sh"
source "$HERE/../maintenance.sh"

lock() { exec 8>"$STATE/.lock"; flock -n 8 || stop 'eine andere Phase läuft gerade.'; }
done_() { date -u +%FT%TZ | atomic "$STATE/done/$1"; }
undone() { rm -f "$STATE/done/$1"; }
is_done() { [[ -e $STATE/done/$1 ]]; }
hw() { python3 -I "$HERE/mag_hw.py" "$@"; }
boot_id() { cat "$R/proc/sys/kernel/random/boot_id"; }
training() { [[ -e $R/run/mag-lehrer-exclusive.json ]]; }
idol_busy() { grep -lqE '"state": *"(running|queued)"' "$R"/var/lib/mag-idol/jobs/*/status.json 2>/dev/null; }
runtime_bin() {
  local sub=; [[ ${1:-cpu} == cpu ]] || sub=/$1
  jq -r --arg s "$sub" '"\(.runtime.dir)/\(.runtime.rev)\($s)/bin"' "$R$LIB/models.json" | sed "s|^|$R|"
}

backup_target() {
  local repo
  repo=$(sed -n 's/^MAG_SYSTEM_REPO=//p' "$R/etc/mag-backup/system.env" 2>/dev/null | tr -d "\"'" | tail -1 || :)
  if [[ -n $repo ]]; then echo "$repo"; elif mountpoint -q "$R/mnt/mag-backup" 2>/dev/null; then echo /mnt/mag-backup/mag-system; fi
}
kern_files() {
  local d
  for d in /var/lib/kern-lehrer /opt/kern-lehrer /opt/kern-lehrer-dienst; do
    [[ -d $R$d ]] || continue
    # The trainer's jobs whole; of the workspaces the policies, checkpoints and settings.
    if [[ $d == /var/lib/* ]]; then find "$R$d" -type f -print0
    else find "$R$d" -type f \( -name '*.onnx' -o -name '*.ckpt' -o -name '*.pt' -o -name '*.toml' \) -print0; fi
  done
}
# Only for explicit backup without --local-only. Keep snapshots separate
# from full system restores and never inspect a guest or the room store.
backup_move() {
  local repo dir new=$1
  repo=$(backup_target)
  local -a paths=("$new") opts=(-r "$repo")
  if [[ -f $R/etc/mag-backup/system.env ]]; then set -a; source "$R/etc/mag-backup/system.env"; set +a; fi
  if [[ -z ${RESTIC_PASSWORD_FILE:-} ]]; then opts+=(--insecure-no-password); fi
  if [[ -z $R ]]; then
    source "$REPO/ops/host.sh"
    for dir in /opt/kern-lehrer /opt/kern-lehrer-dienst /var/lib/kern-lehrer "$MAG_MODELS_HOME" "$MAG_IDOL_BASE/weights"; do
      if [[ -d $dir ]]; then paths+=("$dir"); fi
    done
  fi
  restic "${opts[@]}" cat config >/dev/null 2>&1 || restic "${opts[@]}" init
  local id
  id=$(restic "${opts[@]}" backup --tag hardware --exclude 'hyperflow-h3' --json "${paths[@]}" |
    jq -er 'select(.message_type=="summary")|.snapshot_id|select(length>0)')
  local have want
  want=$(wc -l < "$new/kern.sha256")
  have=$(restic "${opts[@]}" ls --json "$id" /var/lib/kern-lehrer /opt/kern-lehrer /opt/kern-lehrer-dienst --recursive |
    jq -r 'select(.type == "file") | .path' |
    awk '/^\/var\/lib\// || /\.(onnx|ckpt|pt|toml)$/' | wc -l)
  (( have >= want )) || stop "in der Sicherung liegen $have von $want Kern-Dateien"
  restic "${opts[@]}" check
}

source "$HERE/proof.sh"
source "$HERE/services.sh"
expected() { jq -r --arg k "$1" '.[$k] // ({mi50: 3, m10: 4}[$k])' "$STATE/counts.json" 2>/dev/null || { [[ $1 == mi50 ]] && echo 3 || echo 4; }; }
keep_counts() {
  local mi50 m10; mi50=$(expected mi50) m10=$(expected m10)
  while (( $# )); do case $1 in --mi50) mi50=$2; shift 2 ;; --m10) m10=$2; shift 2 ;; *) shift ;; esac; done
  jq -n --argjson a "$mi50" --argjson b "$m10" '{mi50: $a, m10: $b}' > "$STATE/counts.json"
}
need_preflight() {
  is_done preflight || stop 'erst migrate.sh preflight ohne FAIL.'
  [[ $(cat "$STATE/preflight.boot") == "$(boot_id)" ]] || stop 'seit der Prüfung wurde neu gestartet: migrate.sh preflight noch einmal.'
}

# A script of the repository; in a made-up host its stand-in (ops/a/b.sh -> bin/ops-a-b).
tool() {
  local script=$1; shift
  if [[ -n $R ]]; then script=${script%.sh}; "$R/bin/${script//\//-}" "$@"; else bash "$REPO/$script" "$@"; fi
}
save_config() {
  install -d -m 0755 "$1"
  save_numa "$1"
  local f
  for f in /etc/mag-stack/hardware.json /etc/mag-stack/hardware.env "$LIB/models.json"; do
    if [[ -e $R$f ]]; then cp -a "$R$f" "$1/$(basename "$f")"; fi
  done
}
# A saved configuration back in its place: with its plan, or without one.
put_config() {
  local from=$1 f
  restore_numa "$from"
  for f in hardware.json hardware.env; do
    if [[ -e $from/$f ]]; then cp -a "$from/$f" "$R/etc/mag-stack/$f"; else rm -f "$R/etc/mag-stack/$f"; fi
  done
  [[ ! -e $from/models.json ]] || install -m 0644 "$from/models.json" "$R$LIB/models.json"
  if [[ -e $R/etc/mag-stack/hardware.json ]]; then python3 -I "$HERE/units.py" apply --root "${R:-/}"
  else
    systemctl disable mag-hw.service 2>/dev/null || :
    python3 -I "$HERE/units.py" remove --root "${R:-/}"
    rm -rf "$R/run/mag-hw"
  fi
  systemctl daemon-reload
}

drop_hold() {
  local u
  check_guards
  vision_guard release
  rm -f "$R$HOLD"
  for u in "${HELD[@]}"; do
    rm -f "$R$CONTROL/$u.d/$HOLD_DROPIN"
    rmdir "$R$CONTROL/$u.d" 2>/dev/null || :
  done
  systemctl daemon-reload
}
# The start order: what others need first. The room last, so that it finds its
# model, its voice and its cards. A model that was switched off stays off.
start_all() {
  local u d state=
  systemctl restart mag-cpu-tune.service || stop mag-cpu-tune
  # Everything that got other CPUs and runs takes them up now.
  for d in "$R$CONTROL"/*.service.d; do
    [[ -e $d/80-mag-hardware.conf ]] || continue
    u=$(basename "$d" .d)
    case $u in mag-lehrer*|mag-120.service|mag-modeld.service|mag-model@*|mag-idol.service|mag-h3d.service|mag-cpu-tune.service|*@.service) continue ;; esac
    systemctl try-restart "$u" || stop "$u"
  done
  systemctl restart mag-modeld.service
  for u in mag-h3d.service mag-idol.service mag-120.service; do
    if [[ $u == mag-h3d.service ]] && ! systemctl is-enabled --quiet "$u" && ! grep -Fxq "$u" "$STATE/before/active"; then continue; fi
    if [[ $u != mag-120.service ]] && idol_busy && systemctl is-active --quiet "$u"; then
      stop "$u beschäftigt, später wiederholen"
    fi
    systemctl restart "$u" || stop "$u startet nicht"
  done
  prior_services restore
  echo 'Warte auf das Modell (Laden dauert einige Minuten) ...'
  local tries=${MAG_MIGRATE_TRIES:-450} asked=0
  for (( ; tries > 0; tries-- )); do
    state=$(jq -r '.bots.lena | "\(.state) \(.restart_pending)"' "$R/run/mag-models/status.json" 2>/dev/null || :)
    case $state in
      'ready true') (( asked )) || "$R$LIB/mag-modeld" ctl lena restart; asked=1 ;;
      'ready false') echo 'Modell bereit.'; return ;;
      stopped*|paused*) echo 'Das Modell ist ausgeschaltet und bleibt es (Seite: Assistent an/aus).'; return ;;
      failed*|missing*|corrupt*) (( tries > 440 )) || stop "Modell: $(jq -r '.bots.lena | "\(.state) \(.detail)"' "$R/run/mag-models/status.json")" ;;
    esac
    sleep "${MAG_MIGRATE_WAIT:-2}"
  done
  stop "das Modell wurde nicht bereit (${state:-keine Meldung}); journalctl -u mag-model@lena"
}

# Only the final successful checks authorise an abort to unlock the teacher.
return_host() {
  old_config
  check_guards
  case $(phase) in
    held) complete_hold ;;
    holding|backed|returning|released|rollback) ;;
    *) stop 'Rückweg nicht nachgewiesen' ;;
  esac
  snapshot pre-restore
  generation
  verify_kern "$GEN"
  phase returning
  restore_host
  drop_hold
  start_all
  prior_services check
  local u
  for u in mag-120.service mag-modeld.service; do
    systemctl is-active --quiet "$u" || stop "$u inaktiv"
  done
  snapshot restored
  phase released
}
