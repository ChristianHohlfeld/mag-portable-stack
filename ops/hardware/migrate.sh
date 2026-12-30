#!/usr/bin/env bash
# MAG onto another board and other cards, one phase after the other. The disk
# moves with it; no service is edited by hand. Root, on the host itself.
#
#   before the conversion, on the old hardware
#     migrate.sh prepare --yes         local check, recovery copy and hold (no other disk)
#     migrate.sh check                 what is missing for the move (reads only)
#     migrate.sh backup                the whole host with models and Kern's data to another disk
#     migrate.sh check|backup --local-only
#                                      no backup disk: only the state before, on this SSD, for rollback.sh
#     migrate.sh hold --yes            last step: the services end, and what computes stays off at the next start
#   after it, on the new hardware
#     migrate.sh preflight [counts]    the hardware against what was ordered (reads only)
#     migrate.sh drivers --yes         NVIDIA branch 580 for the M10 (then restart the host by hand)
#     migrate.sh runtime               llama.cpp for this processor and these cards, memory test of every card
#     migrate.sh configure [plan]      CPU sets, cards, context: planned, written, installed; starts nothing
#     migrate.sh start                 everything in its order, waits for the model
#     migrate.sh accept                reads the running system and writes down what it is
#     migrate.sh bench --yes ARGS      ops/hardware/bench.py with the model of the service paused
#   any time
#     migrate.sh status                where it stands
#     migrate.sh release               undo of hold on the same hardware
#     rollback.sh                      back (ops/hardware/rollback.sh)
#
# counts after prepare: --mi50 3 --m10 4 --nvme 1 --cores 48 --ram-gib 384 (what is built in; they are kept)
# plan:   --backend cpu|hip|cuda --count N --context KEEP|128k|256k|N --service-cores N
#
# Every phase can be run again. None restarts the host, touches the Kern
# trainer, raises a power limit, or deletes data. Tests: MAG_MIGRATE_ROOT is a
# made-up root with fakes of systemctl, virsh and apt-get in its bin/.
set -euo pipefail
HERE=$(cd -- "$(dirname -- "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)
REPO=$(cd -- "$HERE/../.." && pwd)
# shellcheck source=migrate-lib.sh
source "$HERE/migrate-lib.sh"
verb=${1:-status}; (( $# == 0 )) || shift

yes=0 local_only=0 rest=()
for a in "$@"; do
  case $a in --yes) yes=1 ;; --local-only) local_only=1 ;; *) rest+=("$a") ;; esac
done
[[ $local_only == 0 || $verb == check || $verb == backup ]] || stop '--local-only gilt nur für check und backup.'
NO_BACKUP='Ohne Sicherung auf einem anderen Datenträger: ein Defekt der SSD ist dann nicht abgesichert, Chats, VMs, Modelle und Kern-Daten wären verloren.'
confirm() { (( yes )) || stop "$1 Mit --yes bestätigen."; }

p_check() {
  local bad=0
  ok() { echo "ok    $*"; }; warn() { echo "WARN  $*"; }; fail() { echo "FAIL  $*"; bad=1; }
  if grep -aq pin-all "$R/usr/local/bin/magbot" 2>/dev/null && grep -q ctx_per_slot "$R$LIB/run.sh" 2>/dev/null; then ok 'der ausgerollte Stand kennt den Hardware-Plan'
  else fail 'der ausgerollte Stand kennt den Hardware-Plan nicht: erst diesen Branch freigeben, mergen und ausrollen'; fi
  if training; then fail 'ein Kern-Training läuft'; else ok 'kein Kern-Training'; fi
  if idol_busy; then fail 'Idol rechnet oder hat Wartende'; else ok 'Idol ruht'; fi
  if [[ -n $(backup_target) ]]; then ok "Sicherungsziel $(backup_target)"
  elif (( local_only )); then warn "$NO_BACKUP"
  else fail 'kein Sicherungsziel auf einem anderen Datenträger: unter /mnt/mag-backup einhängen oder MAG_SYSTEM_REPO in /etc/mag-backup/system.env setzen'; fi
  if bash "$HERE/boot-check.sh"; then ok 'Startkette'; else fail 'Startkette prüfen'; fi
  if bash "$REPO/ops/network/inputs.sh"; then ok 'MAG-BAMBU'; else fail 'MAG-BAMBU Eingaben fehlen'; fi
  local missing=()
  for m in ahci nvme tg3 igb ixgbe i40e bnxt_en amdgpu kvm_amd amd64_edac k10temp ipmi_si; do modinfo -n "$m" >/dev/null 2>&1 || missing+=("$m"); done
  if (( ${#missing[@]} )); then fail "Treiber fehlen im Kernel: ${missing[*]}"; else ok 'Treiber für das neue Board im Kernel'; fi
  if apt-cache policy "$NV_HEADLESS" 2>/dev/null | grep 'Candidate: 580' >/dev/null; then ok 'NVIDIA-Zweig 580 in den Paketquellen'; else warn 'NVIDIA-Zweig 580 nicht in den Paketquellen (apt-get update)'; fi
  local free; free=$(df -BG --output=avail "$R/" | tail -1 | tr -dc 0-9)
  if (( free >= 40 )); then ok "$free GB frei"; else fail "nur $free GB frei, 40 nötig"; fi
  echo; echo 'Hardware, wie sie jetzt ist:'
  hw check --profile host --mi50 0 --m10 0 --nvme 0 --cores 1 --ram-gib 1 || fail "Hardwareprüfung des bisherigen Rechners fehlgeschlagen"
  (( ! bad )) || { echo; echo 'Noch nicht bereit (FAIL oben).'; return 1; }
  if (( local_only )); then echo; echo 'Bereit. Weiter mit: migrate.sh backup --local-only'
  else echo; echo 'Bereit. Weiter mit: migrate.sh backup'; fi
}

p_backup() {
  ! training || stop 'ein Kern-Training läuft; seine Daten ändern sich gerade.'
  (( local_only )) || [[ -n $(backup_target) ]] || stop 'kein Ziel auf einem anderen Datenträger (migrate.sh check sagt, wie).'
  identify initial
  if [[ -d $STATE/before ]] && ! on_new_hardware; then old_config; fi
  if on_new_hardware; then stop 'das ist schon die neue Hardware; der Stand davor wird nicht überschrieben.'; fi
  # The state before, as files of its own: what rollback.sh puts back.
  [[ ! -e $R$HOLD ]] || stop 'bereits angehalten, vorherigen Stand behalten'
  guard_kern
  local new="$STATE/before.next"
  if [[ -e $new ]]; then mv "$new" "$STATE/partial.$(date +%s%N)"; fi
  install -d -m 0700 "$new"
  hw detect > "$new/hardware.json"
  [[ $(identity "$new/hardware.json") == intel ]] || stop 'Identität'
  capture_services "$new"
  local f
  for f in "$LIB/models.json" /etc/mag-stack /etc/netplan /etc/default/grub /etc/fstab /etc/systemd/system.control \
    /etc/udev/rules.d/99-mag-bambu-{ap,modeswitch}.rules /etc/modules-load.d/hw-sensors.conf \
    /etc/systemd/system/mag-lehrer{,-update}.service.d /etc/systemd/system/mag-bambu-ap.service \
    /usr/local/lib/mag-hw-wacht /etc/systemd/system/mag-{hw-wacht,absturz-bericht}.{timer,service}; do
    [[ -e $R$f ]] || continue
    install -d "$new/files$(dirname "$f")"; cp -a "$R$f" "$new/files$f"
  done
  dpkg-query -W -f '${db:Status-Abbrev} ${Package}\n' | awk '$1 == "ii" {print $2}' > "$new/packages.txt"
  grep -E "$NV_PACKAGES" "$new/packages.txt" > "$new/nvidia-packages.txt" || :
  local d
  local domains; domains=$(vms --all)
  for d in $domains; do virsh dumpxml --inactive "$d" > "$new/$d.xml"; done
  local bin; bin=$(runtime_bin)
  save_numa "$new"
  [[ ! -x $bin/llama-server ]] || cp -a "$bin" "$new/runtime-bin"
  save_host "$new"
  save_kern "$new"
  if (( local_only )); then
    date -u +%FT%TZ > "$new/local-only"
    keep_before "$new"
    done_ backup
    echo "Der Stand davor liegt in $STATE/before (nur auf dieser SSD)."
    echo "$NO_BACKUP"
    echo 'Weiter mit: migrate.sh hold --yes, unmittelbar vor dem Umbau.'
    return
  fi
  echo 'Prüfsummen der Kern-Daten (nur gelesen) ...'
  kern_files | xargs -0r sha256sum > "$new/kern.sha256"
  # Now the whole host, models and Kern's checkpoints with it.
  tool ops/backup/system.sh --with-models
  local have want
  want=$(wc -l < "$new/kern.sha256")
  have=$(kern_in_snapshot)
  (( have >= want )) || stop "in der Sicherung liegen $have von $want Kern-Dateien"
  keep_before "$new"
  done_ backup
  echo "Gesichert nach $(backup_target), $want Kern-Dateien mit Prüfsumme. Nicht darin: die H3-Gewichte (Lizenz; sie bleiben auf der SSD) und Zwischenspeicher."
  echo 'Weiter mit: migrate.sh hold --yes, unmittelbar vor dem Umbau.'
}

# The new state before in its place; an older one is kept beside it.
keep_before() {
  local p
  cp "$1/hardware.json" "$1/origin.json"
  (cd "$1" && sha256sum origin.json | atomic origin.sha256)
  snapshot publish "$1"
  # Compatibility copies. The authoritative pair moves with the generation.
  atomic "$STATE/origin.json" < "$STATE/before/origin.json"
  atomic "$STATE/origin.sha256" < "$STATE/before/origin.sha256"
  rm -f "$STATE/converted" "$STATE/returned" "$STATE/guard.pending"
  rm -f "$STATE/latest" "$STATE/memtest.json" "$STATE/kern-permit"
  for p in hold preflight drivers runtime configure start accept; do undone "$p"; done
  rm -f "$STATE/counts.json"
}

p_hold() {
  is_done backup || stop 'erst migrate.sh backup (ohne Platte dafür: migrate.sh backup --local-only).'
  ! training || stop 'ein Kern-Training läuft.'
  ! idol_busy || stop 'Idol rechnet oder hat Wartende; ein Auftrag geht vor.'
  confirm 'Damit enden Raum, Bots, Modell und Idol, bis der Rechner umgebaut ist.'
  identify
  on_new_hardware && stop 'das ist schon die neue Hardware.'
  bash "$REPO/ops/network/inputs.sh" || stop 'MAG-BAMBU fehlt'
  if [[ -z $R ]]; then bash "$REPO/ops/network/lan.sh" --tools; fi
  old_config
  snapshot pre-restore
  guard_kern
  verify_kern "$STATE/before"
  python3 -I "$HERE/check-kern.py" "${R:-/}" || stop "Kern-Stand prüfen"
  # Off at the next start, whatever hardware is there then: the plan is not made yet.
  install -d "$R/etc/mag-stack"
  hold_marker
  local u
  for u in "${HELD[@]}"; do
    install -d "$R$CONTROL/$u.d"
    local file="$R$CONTROL/$u.d/$HOLD_DROPIN"
    [[ ! -e $file ]] || grep -qxF '# ops/hardware/migrate.sh hold' "$file" || stop 'Fremde Sperre'
    printf '# ops/hardware/migrate.sh hold\n[Unit]\nConditionPathExists=!%s\n' "$HOLD" | atomic "$file"
  done
  vision_guard hold
  # A new board has other interface names: any cabled port gets an address. It
  # is read at the next start; the network of now is not touched.
  [[ -d $R/etc/netplan ]] || stop "Netplan fehlt"
  if [[ -d $R/etc/netplan ]]; then
    [[ ! -e $R$NETPLAN ]] || grep -q '^# ops/hardware/migrate.sh hold:' "$R$NETPLAN" || stop "$NETPLAN ist fremd"
    printf '%s\n' '# ops/hardware/migrate.sh hold: the ports of another board. rollback.sh removes it.' \
      'network:' '  version: 2' '  ethernets:' '    zz-mag-any-port:' '      match: {name: "en*"}' '      dhcp4: true' '      optional: true' > "$R$NETPLAN"
    chmod 600 "$R$NETPLAN"
    snapshot stage
    if [[ -z $R ]]; then netplan generate; fi
  fi
  systemctl daemon-reload
  # As at a power-off: the switches Chris set on the page stay as they are.
  for u in "${HELD[@]}"; do systemctl stop "$u"; done
  quiet_vms
  if [[ -z $R ]]; then
    bash "$REPO/ops/network/stage.sh" move
    bash "$REPO/ops/host/base.sh" move
    bash "$REPO/ops/host/firewall.sh" stage
    install -D -m 0644 "$REPO/ops/boot/needrestart-mag.conf" /etc/needrestart/conf.d/mag-stack.conf
  fi
  snapshot stage
  done_ hold
  echo 'Angehalten. Jetzt den Rechner herunterfahren und umbauen.'
  echo 'Danach: migrate.sh preflight. Doch nicht umbauen: migrate.sh release.'
}

p_prepare() {
  confirm 'Sperrt den Wiederanlauf und hält MAG an.'
  local_only=1
  p_check
  if [[ -z $R ]]; then
    bash "$REPO/ops/network/lan.sh" --tools
    for cmd in lsinitramfs unshare ipmitool usb_modeswitch dnsmasq hostapd iw nft; do
      command -v "$cmd" >/dev/null || stop "$cmd fehlt"
    done
    modinfo aic_load_fw >/dev/null
    [[ $(modinfo -F version aic8800_fdrv) == 6.4.3.0 ]]
    (cd /lib/firmware/aic8800D80 && sha256sum --strict -c "$REPO/ops/network/ugreen/firmware.sha256")
    dpkg-query -W -f='${Status}' amd64-microcode | grep -Fx 'install ok installed' >/dev/null ||
      stop 'amd64-microcode vor dem Umbau installieren, danach update-initramfs -u'
  fi
  p_backup
  keep_counts --mi50 3 --m10 4
  p_hold
}

p_kern() {
  confirm 'Erlaubt den separaten Lehrerstart ohne Update.'
  [[ -e $R$KLOCK && ! -e $R$HOLD ]] || stop 'Lehrer nicht gesperrt oder MAG noch angehalten'
  generation
  verify_kern "$GEN"
  teacher_present || stop 'Kern-Lehrer fehlt'
  python3 -I "$HERE/check-kern.py" "${R:-/}" || stop 'Kern-Stand prüfen'
  if on_new_hardware; then
    is_done accept && [[ -s $STATE/accept.boot && $(cat "$STATE/accept.boot") == "$(boot_id)" ]] || stop 'erst accept auf dem aktuellen Boot'
    p_accept
    jq -e '.kern | length == 2' "$R/etc/mag-stack/hardware.json" >/dev/null || stop 'Kern braucht zwei MI50'
  fi
  kern_idle
  owned "$KLOCK"
  if [[ -z $R ]]; then
    source "$REPO/ops/host.sh"
    local work=/opt/kern-lehrer-dienst trainer build mode=fresh
    local rocm=$MAG_IDOL_BASE/rocm-6.3.4/current
    trainer=$work/build-hip/kern_lehrer
    [[ -x $trainer && -s $work/build-hip/BUILD ]] || stop 'Trainer fehlt'
    build=$(sudo -Hu "$MAG_OWNER" env LD_LIBRARY_PATH="$rocm/lib:$rocm/lib64" \
      "$work/kern/tools/trainer_id.sh" "$trainer")
    [[ $build =~ ^[0-9a-f]{40}$ && $build == "$(cat "$work/build-hip/BUILD")" ]] || stop 'Trainer-ID abweichend'
    local result
    result=$(python3 -I "$HERE/check-kern.py" /)
    if [[ $result == Iteration* ]]; then mode=resume; fi
    bash "$REPO/ops/host/firewall.sh" install
    install -D -m 0644 "$REPO/ops/boot/needrestart-mag.conf" /etc/needrestart/conf.d/mag-stack.conf
    bash "$REPO/ops/install/resume-guard.sh" "$mode"
    sudo -Hu "$MAG_OWNER" env LD_LIBRARY_PATH="$rocm/lib:$rocm/lib64" ROCR_VISIBLE_DEVICES=0,1 \
        taskset -c 0-55 python3 -I "$HERE/load-test.py" / "$trainer"
  fi
  verify_kern "$GEN"
  if on_new_hardware; then p_accept; else prior_services check; fi
  kern_idle
  boot_id | atomic "$STATE/kern-permit"
  unlock "$KLOCK" mag-lehrer.service
  echo 'Lehrer freigegeben. Erst jetzt manuell starten, Iteration im Log prüfen, danach updates --yes.'
}

p_updates() {
  confirm 'Erlaubt den gepinnten Prüf-Timer im Leerlauf.'
  [[ ! -e $R$KLOCK && ! -e $R$HOLD && -e $R$ULOCK ]] || stop 'erst Lehrer prüfen'
  ! training || stop 'Training aktiv'
  [[ -s $STATE/kern-permit && $(cat "$STATE/kern-permit") == "$(boot_id)" ]] || stop 'Lehrerfreigabe fehlt'
  if on_new_hardware; then
    is_done accept || stop 'erst accept'
    p_accept
  else prior_services check
  fi
  generation
  python3 -I "$HERE/progress.py" "$GEN/recovery" "${R:-/}" || stop 'Fortsetzung fehlt'
  if [[ -z $R ]]; then
    bash "$REPO/ops/install/verify-teacher.sh"
    systemctl is-active --quiet mag-lehrer.service
    curl --noproxy '*' -fsS --max-time 10 -H 'X-Kern-Lehrer: 1' http://127.0.0.1:8799/v1/current |
      jq -e '(.job // .) | .state=="done" or .state=="stopped"' >/dev/null || stop 'Lehrer nicht im Leerlauf'
  fi
  unlock "$ULOCK" mag-lehrer-update.service mag-lehrer-update.timer
  echo 'Updates entsperrt. Timer nur bei Bedarf bewusst starten.'
}

p_release() {
  ! on_new_hardware || stop 'andere Hardware als vor dem Umbau: migrate.sh configure, dann start.'
  old_config
  restore_host
  drop_hold
  start_all
}

p_preflight() {
  local m10 mi50 i
  m10=$(expected m10); mi50=$(expected mi50)
  [[ " $* " == *" --m10 "* ]] || set -- "$@" --m10 "$m10"
  [[ " $* " == *" --mi50 "* ]] || set -- "$@" --mi50 "$mi50"
  local -a opts=("$@")
  for i in "${!opts[@]}"; do if [[ ${opts[i]} == --m10 ]]; then m10=${opts[i+1]:-}; fi; done
  invalidate preflight runtime configure start
  if [[ ! -e $R/proc/driver/nvidia/version && $m10 != 0 ]]; then
    echo '(Der NVIDIA-Treiber ist noch nicht geladen: die M10 werden am Bus gezählt. Nach „drivers“ noch einmal prüfen.)'
    set -- "$@" --bus-only
  fi
  local rc=0
  hw check "$@" --profile epyc | tee "$STATE/preflight.txt" || rc=$?
  if (( rc )); then
    undone preflight
    echo; echo 'Nicht abgenommen (FAIL oben): beheben. Ist bewusst weniger eingebaut, die Zahlen angeben, z. B. --m10 8.'; return 1
  fi
  keep_counts "$@"
  boot_id > "$STATE/preflight.boot"
  if [[ " $* " == *" --bus-only "* ]]; then echo; echo 'Weiter mit: migrate.sh drivers --yes'
  else done_ preflight; echo; echo 'Weiter mit: migrate.sh runtime. Die Zeilen OPEN kann nur jemand am Gerät beantworten.'; fi
}

p_drivers() {
  invalidate runtime configure start
  if [[ $(expected m10) == 0 ]]; then echo 'Keine M10 vorgesehen: kein NVIDIA-Treiber nötig.'; done_ drivers; return; fi
  local kernel; kernel=$(uname -r)
  local want=("$NV_HEADLESS" nvidia-utils-580 "linux-modules-nvidia-580-$kernel")
  local gone; gone=$(dpkg-query -W -f '${db:Status-Abbrev} ${Package}\n' | awk '$1 == "ii" {print $2}' | grep -E "$NV_PACKAGES" | grep -vE -- '-580' || :)
  local missing=() p
  for p in "${want[@]}"; do dpkg-query -W -f '${db:Status-Abbrev}' "$p" 2>/dev/null | grep '^ii' >/dev/null || missing+=("$p"); done
  if [[ -z $gone && ${#missing[@]} == 0 ]]; then
    done_ drivers; echo 'NVIDIA-Zweig 580 ist installiert.'
    [[ -e $R/proc/driver/nvidia/version ]] || echo 'Noch nicht geladen: den Rechner einmal neu starten, dann migrate.sh preflight.'
    return
  fi
  local remove=(); for p in $gone; do remove+=("$p-"); done
  local plan; plan=$(LC_ALL=C apt-get -s install "${want[@]}" "${remove[@]}") || stop "apt kann den Wechsel nicht auflösen: $(tail -n 3 <<<"$plan")"
  local other; other=$(awk '$1 == "Remv" {print $2}' <<<"$plan" | grep -vE 'nvidia' || :)
  [[ -z $other ]] || stop "der Treiberwechsel würde anderes entfernen: $(tr '\n' ' ' <<<"$other")"
  grep -E '^(Inst|Remv)' <<<"$plan" || :
  confirm 'Das wechselt den NVIDIA-Treiber auf Zweig 580.'
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${want[@]}" "${remove[@]}"
  done_ drivers
  undone preflight
  echo "Installiert für den Kernel $kernel. Ein neuer Kernel braucht linux-modules-nvidia-580-<Version> dazu."
  echo 'Jetzt den Rechner neu starten, dann: migrate.sh preflight.'
}

p_toolchain() {
  need_preflight
  confirm 'Installiert fehlende Werkzeuge für die GPU-Laufzeiten.'
  source "$REPO/ops/host.sh"
  local -a packages=(build-essential git cmake ninja-build libnuma-dev libdrm-dev libelf-dev)
  if [[ $(expected m10) != 0 ]]; then packages+=(nvidia-cuda-toolkit g++-12); fi
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends --no-remove "${packages[@]}"
  if [[ $(expected mi50) != 0 && ! -x $MAG_IDOL_BASE/rocm-6.3.4/current/lib/llvm/bin/clang++ ]]; then
    [[ -z $R ]] || stop 'kein echter Build im Test'
    sudo -Hu "$MAG_OWNER" bash "$REPO/ops/video/h3/rocm.sh"
  fi
}

p_runtime() {
  invalidate runtime configure start
  need_preflight
  memory_proof
  ! training || stop 'ein Kern-Training läuft.'
  # shellcheck source=../host.sh
  source "$REPO/ops/host.sh"
  local cpus; cpus=$(hw plan --models "$LIB/models.json" | jq -r .cpu.service)
  owner() { if [[ -n $R ]]; then "$@"; else sudo -u "$MAG_OWNER" -H env MAG_BUILD_CPUS="$cpus" MAG_HARDWARE_ENV="$STATE/build.env" "$@"; fi; }
  build() { if [[ -n $R ]]; then tool "$@"; else owner bash "$REPO/$1" "${@:2}"; fi; }
  if [[ -z $R && $(expected mi50) != 0 ]]; then
    bash "$REPO/ops/idol/power-cap.sh"
    hw detect | jq -e 'all(.gpus[] | select(.kind=="mi50"); .power_cap_w>0 and .power_cap_w<=72)' >/dev/null ||
      stop 'MI50-Leistungsgrenze vor Last nicht bestätigt.'
  fi
  hw detect | jq -e --argjson amd "$(expected mi50)" --argjson nv "$(expected m10)" '
    .ecc.readable and .ecc.controllers>0 and .ecc.corrected==0 and .ecc.uncorrected==0 and
    all(.gpus[]; .ready) and
    ([.gpus[]|select(.kind=="mi50")]|length|.>=$amd and (.==0 or $amd>0)) and
    ([.gpus[]|select(.kind=="m10")]|length|.>=$nv and (.==0 or $nv>0))' >/dev/null || stop 'ECC oder Kartenbestand vor Last'
  # The builds must know that this is not the processor of the old binaries.
  printf 'MAG_BUILD_CPUS=%s\n' "$cpus" > "$STATE/build.env"; chmod 755 "$STATE"; chmod 644 "$STATE/build.env"
  build ops/models/build-runtime.sh
  local backend kind devices env_ out
  for backend in hip cuda; do
    kind=mi50; [[ $backend == hip ]] || kind=m10
    [[ $(expected $kind) != 0 ]] || continue
    build ops/hardware/build-gpu-runtime.sh "$backend"
    # Every card on its own: memory pattern and the rate of its way to the host.
    # Lower-only, as at every start of Idol.
    [[ $backend != hip || ! -x $R/usr/local/lib/mag-idol/power-cap.sh ]] || "$R/usr/local/lib/mag-idol/power-cap.sh"
    devices=$(hw detect | jq -r --arg k "$kind" '[.gpus[] | select(.kind == $k and .ready) | .pci] | join(",")')
    [[ -n $devices ]] || stop "keine bereite Karte für $backend"
    local resolved
    resolved=$(hw resolve --backend "$backend" --devices "$devices") || stop 'GPU-Zuordnung fehlgeschlagen'
    mapfile -t env_ <<< "$resolved"
    out="$STATE/probe-$backend.jsonl"
    owner env "${env_[@]}" "$(runtime_bin "$backend")/gpu-probe" 0 | tee "$out" || stop "eine Karte hat den Speichertest nicht bestanden ($out)"
    python3 -I "$HERE/probe-proof.py" "$devices" "$out" || stop 'Speichertest nicht bestanden'

  done
  (cd "$STATE" && sha256sum counts.json preflight.boot probe-*.jsonl | atomic probes.sha256)
  done_ runtime
  echo 'Weiter mit: migrate.sh configure (ohne Angaben: das Modell auf der CPU mit dem bisherigen Kontext).'
}

p_configure() {
  invalidate configure start
  runtime_proof
  ! training || stop 'ein Kern-Training läuft.'
  is_done runtime || stop 'erst migrate.sh runtime.'
  keep="$STATE/configs/$(date +%Y%m%d-%H%M%S-%N)"
  # First whether it can be planned at all; nothing is written until then.
  hw plan --models "$LIB/models.json" "$@" > "$STATE/plan.next" || stop 'so lässt es sich nicht planen (Grund oben); nichts geändert.'
  local backend; backend=$(jq -r .model.backend "$STATE/plan.next")
  [[ -x $(runtime_bin "$backend")/llama-server ]] || stop "die Laufzeit $backend ist nicht gebaut (migrate.sh runtime)"
  save_config "$keep"
  snapshot seal-config "$keep"
  # EXIT, not ERR: a failure inside a function ends the script without the latter.
  trap 'echo "Fehlgeschlagen: der vorige Stand wird zurückgelegt." >&2; put_config "$keep"; rm -rf "$keep"' EXIT
  hw plan --models "$LIB/models.json" --write "$@" >/dev/null
  python3 -I "$HERE/units.py" apply --root "${R:-/}"
  systemctl daemon-reload
  systemctl enable mag-hw.service
  MAG_REPLACE_MODEL_CONFIG=placement tool ops/models/install.sh
  "$R/usr/local/bin/magbot" pin-all
  trap - EXIT
  rm -f "$STATE/plan.next"
  fingerprint | atomic "$STATE/plan.sha256"
  done_ configure; undone start; undone accept
  jq -r '"Modell: \(.model.backend) \(.model.devices | join(" ")), Kerne \(.model.cpus), \(.model.slots) Plätze, je Bot \(.model.usable_per_bot) Token nutzbar",
         "Übrige Dienste: CPUs \(.cpu.service)", "Kern: \(.kern | join(" "))", "Idol: \(.idol | join(" "))", (.notes[] | "Hinweis: " + .)' "$R/etc/mag-stack/hardware.json"
  echo "Voriger Stand: $keep. Weiter mit: migrate.sh start"
}

p_start() {
  if on_new_hardware && [[ ! -e $R/etc/mag-stack/hardware.json ]]; then stop 'andere Hardware und kein Plan: erst migrate.sh configure.'; fi
  ! training || stop 'ein Kern-Training läuft.'
  invalidate start
  if on_new_hardware; then
    runtime_proof
    is_done configure && [[ $(fingerprint) == "$(cat "$STATE/plan.sha256")" ]] || stop 'erst configure'
  fi
  if [[ -e $R/etc/mag-stack/hardware.json ]]; then check_live; fi
  if [[ -z $R && $MACHINE == epyc ]]; then bash "$REPO/ops/host/firewall.sh" install; fi
  drop_hold
  start_all
  if on_new_hardware; then required_services; fi
  done_ start
  echo 'Weiter mit: migrate.sh accept'
}

p_accept() {
  local bad=0 out="$STATE/accept.txt"
  invalidate
  ! training || stop 'Training aktiv'
  on_new_hardware || stop 'EPYC erforderlich'
  runtime_proof
  is_done start && is_done configure && [[ $(fingerprint) == "$(cat "$STATE/plan.sha256")" ]] || stop 'erst start, noch mit der vorigen Konfiguration'
  check_live validate
  required_services
  row() { printf '%-5s %s\n' "$1" "$2"; [[ $1 != FAIL ]] || bad=1; }
  accept_rows() {
    local m plan="$R/etc/mag-stack/hardware.json"
    if tool ops/health.sh >/dev/null 2>&1; then row ok 'Raum, nginx, Tailscale, Modellwächter'; else row FAIL 'ops/health.sh meldet einen Fehler'; fi
    if jq -e .ok "$R/run/mag-hw/status.json" >/dev/null 2>&1; then row ok 'Hardware wie geplant'; else row FAIL 'Hardware weicht vom Plan ab (journalctl -u mag-hw)'; fi
    if [[ -z $R ]]; then
      if bash "$REPO/ops/network/install.sh" check && systemctl is-active --quiet mag-bambu-dhcp.service; then
        row ok 'MAG-BAMBU, Firewall und DHCP'
      else row FAIL 'MAG-BAMBU, Firewall oder DHCP'; fi
    fi
    m=$(jq -c '.bots.lena' "$R/run/mag-models/status.json" 2>/dev/null || echo '{}')
    if [[ $(jq -r .state <<<"$m") == ready ]]; then row ok 'Modell bereit'; else row FAIL "Modell: $(jq -r '"\(.state) \(.detail)"' <<<"$m")"; fi
    if jq -e --slurpfile p "$plan" '($p[0].model) as $w | .backend == $w.backend and .slots == $w.slots and
         .ctx == ($w.ctx_per_slot // ($w.ctx / $w.slots | floor))' <<<"$m" >/dev/null 2>&1; then
      row ok "Backend $(jq -r .backend <<<"$m"), $(jq -r .slots <<<"$m") Plätze zu $(jq -r .ctx <<<"$m") Token, wie geplant"
    else row FAIL 'Backend, Plätze oder Kontext sind nicht die geplanten'; fi
    if jq -e '.restart_pending == false' <<<"$m" >/dev/null 2>&1; then row ok 'läuft mit der installierten Konfiguration'; else row FAIL 'das Modell läuft noch mit der vorigen Konfiguration'; fi
    local slots; slots=$(curl --noproxy '*' -fsS --max-time 10 "http://127.0.0.1:$(jq -r .port <<<"$m")/slots" 2>/dev/null | jq length 2>/dev/null || echo 0)
    if [[ $slots == "$(jq -r .slots <<<"$m")" ]]; then row ok "$slots Bot-Plätze antworten"; else row FAIL "$slots Bot-Plätze antworten"; fi
    if teacher_present && [[ ! -e $STATE/kern-permit || -e $R$KLOCK ]]; then
      if (generation && verify_kern "$GEN"); then row ok 'Kern-Kopie und Trainer geprüft'; else row FAIL 'Kern-Stand abweichend'; fi
    elif [[ ! -s $STATE/before/kern.sha256 ]]; then row OPEN 'Kern-Daten: keine Prüfsummen von vorher'
    elif sha256sum --quiet -c "$STATE/before/kern.sha256" >/dev/null 2>&1; then row ok "Kern-Daten unverändert ($(wc -l < "$STATE/before/kern.sha256") Dateien)"
    else row WARN 'Kern-Daten sind nicht mehr die von vorher (nach einem neuen Training ist das so; sonst aus der Sicherung prüfen)'; fi
    [[ ! -e $STATE/before/local-only ]] || row OPEN "$NO_BACKUP"
    row OPEN 'Eine echte Frage im Chat jedes Bots, Stop mitten in einer Antwort, Diktat, Browser der VM, ein Bild (Idol)'
    row OPEN 'Temperatur und Leistung unter Dauerlast (jede Karte, CPU, Netzteil), danach PCIe- und ECC-Zähler: migrate.sh preflight'
    row OPEN 'Geschwindigkeit: migrate.sh bench --yes long ... ; vorher gilt kein Ziel als erreicht'
  }
  accept_rows > "$out"; cat "$out"
  bad=$(grep -c '^FAIL' "$out" || :)
  (( bad == 0 )) || { undone accept; return 1; }
  boot_id | atomic "$STATE/accept.boot"
  jq -e --arg b "$(boot_id)" --arg p "$(fingerprint)" 'select(.boot==$b and .plan==$p and .ok) | {boot,plan,at}' "$R/run/mag-hw/status.json" | atomic "$STATE/accept.json"
  done_ accept
}

p_bench() {
  ! training || stop 'ein Kern-Training läuft.'
  confirm 'Währenddessen antwortet kein Bot.'
  # shellcheck source=../host.sh
  source "$REPO/ops/host.sh"
  again=()
  local was rc=0 u; was=$(jq -r '.bots.lena.state // ""' "$R/run/mag-models/status.json" 2>/dev/null || :)
  # Whatever happens to the run, everything that ran before runs again.
  back() { for u in "${again[@]}"; do if [[ $u == model ]]; then "$R$LIB/mag-modeld" ctl lena start; else systemctl start "$u"; fi; done; }
  trap 'back' EXIT
  if [[ $was != stopped && $was != "" ]]; then
    again+=(model)
    "$R$LIB/mag-modeld" ctl lena stop
    for _ in $(seq 1 60); do systemctl is-active --quiet mag-model@lena.service || break; sleep "${MAG_MIGRATE_WAIT:-2}"; done
  fi
  if [[ " $* " == *hip* ]]; then
    ! idol_busy || stop 'Idol rechnet oder hat Wartende; ein Auftrag geht vor.'
    for u in mag-idol.service mag-h3d.service; do if systemctl is-active --quiet "$u"; then again+=("$u"); systemctl stop "$u"; fi; done
  fi
  if [[ -n $R ]]; then "$HERE/bench.py" "$@" || rc=$?; else sudo -u "$MAG_OWNER" -H "$HERE/bench.py" "$@" || rc=$?; fi
  return "$rc"
}

p_status() {
  local p
  [[ ! -e $R$KLOCK ]] || echo "Kern-Lehrer gesperrt"
  [[ ! -e $R$ULOCK ]] || echo "Lehrer-Updates gesperrt"
  for p in backup hold preflight drivers runtime configure start accept; do
    if is_done "$p"; then
      echo "erledigt  $p ($(cat "$STATE/done/$p"))$([[ $p != backup || ! -e $STATE/before/local-only ]] || echo ', nur lokal: keine Sicherung')"
    else echo "offen     $p"; fi
  done
  [[ ! -e $R$HOLD ]] || echo "ANGEHALTEN seit $(cat "$R$HOLD"): Modell und Idol starten nicht (migrate.sh start oder release)"
  if [[ -e $R/etc/mag-stack/hardware.json ]]; then
    jq -r '"Plan: \(.host.board), \(.model.backend) \(.model.devices | join(" ")), je Bot \(.model.usable_per_bot) Token"' "$R/etc/mag-stack/hardware.json"
    jq -r 'if .ok then "Hardware wie geplant" else "ABWEICHUNG: " + (.problems | join("; ")) end' "$R/run/mag-hw/status.json" 2>/dev/null || echo 'mag-hw.service lief seit dem Start nicht'
  else echo 'kein Hardware-Plan: der Rechner läuft wie im Repository beschrieben'; fi
}

case $verb in
  prepare|memory|abort|recover-id|kern|updates|check|backup|hold|preflight|drivers|toolchain|runtime|configure|start|accept|bench|release|status)
    if [[ $verb != status && $verb != check ]]; then lock; mag_job_lock "$R"; fi
    case $verb in
      start|release|accept|kern|updates|memory)
        identify
        if ! on_new_hardware; then old_config; fi ;;
      drivers|toolchain|runtime|configure)
        identify
        on_new_hardware || stop 'EPYC erforderlich'
        touch "$STATE/converted"
        rm -f "$STATE/returned" ;;
    esac
    case $verb in
      drivers|toolchain|runtime|configure|start|release|bench) kern_idle ;;
    esac
    "p_$verb" ${rest[@]+"${rest[@]}"} ;;
  *) sed -n '2,29p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
