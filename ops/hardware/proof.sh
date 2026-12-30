# shellcheck shell=bash
# All authorisations are positive. Never interpret a read error as "same CPU".
identity() {
  jq -er '
    [.board,.cpu.vendor,.cpu.family,.cpu.model,.cpu.name] |
    select(all(.[];type=="string" and length>0)) |
    if (.[0]|startswith("S2600CW")) and .[1:4]==["GenuineIntel","6","79"] and (.[4]|contains("E5-2680 v4")) then "intel"
    elif (.[0]|startswith("MZ32-AR0")) and .[1:4]==["AuthenticAMD","23","49"] and (.[4]|contains("7K62")) then "epyc"
    else error("unbekannt") end' "$@"
}
identify() {
  local before=$STATE/before/hardware.json
  MACHINE=$(hw detect | identity) || stop 'Identität der laufenden Maschine unbekannt'
  if [[ ${1:-} == initial && ! -e $STATE/before && ! -e $STATE/origin.json && ! -e $STATE/done/backup ]]; then
    [[ $MACHINE == intel ]] || stop 'Identität des Altgeräts fehlt'
    return
  fi
  [[ -s $before && ! -L $before && ! -L $STATE/origin.json && ! -L $STATE/origin.sha256 ]] && cmp -s "$before" "$STATE/origin.json" &&
    [[ $(identity "$before") == intel ]] || stop 'Identität fehlt oder beschädigt. Lokale Kopie prüfen.'
  (cd "$STATE" && sha256sum --quiet -c origin.sha256) || stop 'Identität ungesichert'
}
on_new_hardware() { [[ $MACHINE == epyc ]]; }
atomic() { local dest=$1; cat > "$dest.next" && mv -T "$dest.next" "$dest"; }
invalidate() {
  local p
  for p in accept "$@"; do undone "$p"; done
  rm -f "$STATE/accept.boot" "$STATE/accept.json"
}
fingerprint() {
  local plan="$R/etc/mag-stack/hardware.json"
  [[ -s $plan ]] || stop 'kein Plan'
  sha256sum "$plan" | cut -d' ' -f1
}
memory_proof() {
  local id
  id=$(boot_id)
  [[ -n $id && -f $STATE/memtest.json ]] && jq -e --arg b "$id" \
    '.boot==$b and .passes>=1 and .errors==0 and .at<=now' "$STATE/memtest.json" >/dev/null ||
    stop 'Offline-Speichertest nachweisen (memory --passed --yes)'
}
p_memory() {
  invalidate runtime configure start
  rm -f "$STATE/memtest.json"
  on_new_hardware && [[ $# == 1 && $1 == --passed ]] || stop 'Speichertest nicht bestätigt'
  confirm 'Mindestens ein vollständiger Offline-Durchgang ohne Fehler auf der endgültigen Bestückung.'
  jq -n --arg boot "$(boot_id)" '{boot:$boot,at:now,passes:1,errors:0,source:"operator"}' | atomic "$STATE/memtest.json"
}
runtime_proof() {
  need_preflight
  memory_proof
  is_done runtime && (cd "$STATE" && sha256sum --quiet -c probes.sha256) || stop 'erst migrate.sh runtime.'
}
check_live() {
  local digest now
  digest=$(fingerprint)
  now=$(date +%s)
  rm -f "$R/run/mag-hw/status.json"
  if [[ ${1:-} == validate && -z $R ]]; then
    systemctl is-active --quiet mag-hw.service || stop 'mag-hw.service inaktiv'
    hw boot || stop 'Hardware abweichend'
  else
    systemctl restart mag-hw.service || {
    jq -r '.problems[]' "$R/run/mag-hw/status.json" >&2 2>/dev/null || :
    stop 'mag-hw.service fehlgeschlagen'
    }
  fi
  jq -e --arg b "$(boot_id)" --arg p "$digest" --argjson t "$now" \
    '.ok==true and .boot==$b and .plan==$p and .at>=$t and .at<=now' "$R/run/mag-hw/status.json" >/dev/null ||
    stop 'Hardwareprüfung veraltet'
}
required_services() {
  local u
  for u in mag-idol.service mag-120.service mag-modeld.service; do
    systemctl is-active --quiet "$u" || stop "$u inaktiv"
  done
  [[ -f $STATE/before/active ]] || stop 'Dienstinventar fehlt'
  while read -r u; do
    [[ -z $u ]] || systemctl is-active --quiet "$u" || stop "$u zuvor aktiv, jetzt inaktiv"
  done < "$STATE/before/active"
  jq -e 'now-.updated|.>=0 and .<=60' "$R/run/mag-models/status.json" >/dev/null || stop 'Modellstatus veraltet'
  tool ops/install/live.sh move || stop 'Dienstprüfung fehlgeschlagen'
}
hold_marker() {
  if [[ -e $R$HOLD || -L $R$HOLD ]]; then
    [[ ! -L $R$HOLD ]] && cmp -s "$STATE/origin.sha256" "$R$HOLD" || stop 'Fremde Sperre'
  else atomic "$R$HOLD" < "$STATE/origin.sha256"; fi
}
p_recover-id() {
  confirm 'Kennung der gesicherten Maschine wiederherstellen.'
  (cd "$STATE" && sha256sum --quiet -c origin.sha256)
  [[ $(identity "$STATE/origin.json") == intel && -d $STATE/before ]]
  atomic "$STATE/before/hardware.json" < "$STATE/origin.json"
  identify
}
p_abort() {
  confirm 'Vorbereitung auf dem nachgewiesenen Altgerät abbrechen.'
  [[ $(hw detect | identity) == intel && $(identity "$STATE/guard.owner") == intel ]] || stop 'Identität'
  kern_idle
  if [[ -e $STATE/before/teacher ]]; then
    identify
    generation
    verify_kern "$GEN"
  fi
  if [[ -e $R$HOLD ]]; then identify; p_release; fi
  if [[ -e $R$KLOCK ]]; then unlock "$KLOCK" mag-lehrer.service; fi
  if [[ -e $R$ULOCK ]]; then unlock "$ULOCK" mag-lehrer-update.service mag-lehrer-update.timer; fi
  rm -f "$STATE/guard.owner"
  undone backup
}
save_host() {
  [[ -z $R ]] || return 0
  local dst=$1 u f enabled active
  for u in mag-bambu-ap.service mag-bambu.service mag-bambu-dhcp.service mag-hw-wacht.timer mag-absturz-bericht.timer; do
    enabled=no active=no
    if systemctl is-enabled --quiet "$u" 2>/dev/null; then enabled=yes; fi
    if systemctl is-active --quiet "$u"; then active=yes; fi
    echo "$u $enabled $active"
  done > "$dst/units"
  for f in /etc/systemd/system/mag-bambu{,-dhcp}.service /etc/systemd/system/mag-{hw-wacht,absturz-bericht}.{timer,service} \
      /etc/systemd/system/mag-bambu{,-ap}.service.d/{90-local,90-portable}.conf /usr/local/lib/mag-network/bambu.py \
      /etc/mag-stack/bambu.json /etc/modules-load.d/hw-sensors.conf /usr/local/lib/mag-hw-wacht/mag-hw-wacht.py \
      /etc/udev/rules.d/99-mag-bambu-{ap,modeswitch}.rules; do
    [[ ! -L $f ]] || stop "Link: $f"
    echo "$f"
    if [[ -f $f ]]; then install -D -m "$(stat -c %a "$f")" "$f" "$dst/files$f"; fi
  done > "$dst/managed"
}
restore_host() {
  remove_netplan
  if [[ -z $R ]]; then bash "$HERE/restore-host.sh"; fi
}
