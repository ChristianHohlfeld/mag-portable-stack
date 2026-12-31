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
  snapshot verify
  [[ -f $STATE/before/phase && -O $STATE/before/phase && ! -L $STATE/before/phase ]] || stop 'Sperre: Umzugsphase fehlt'
  if [[ -f $STATE/before/guard.owner && $(phase) != aborted ]]; then
    cmp -s "$STATE/before/guard.owner" "$STATE/guard.owner" || stop 'Fremde Sperre'
  fi
  [[ -s $before && ! -L $before && ! -L $STATE/origin.json && ! -L $STATE/origin.sha256 ]] && cmp -s "$before" "$STATE/before/origin.json" &&
    [[ $(identity "$before") == intel ]] || stop 'Identität fehlt oder beschädigt. Lokale Kopie prüfen.'
  (cd "$STATE/before" && sha256sum --quiet -c origin.sha256) || stop 'Identität ungesichert'
}
on_new_hardware() { [[ $MACHINE == epyc ]]; }
atomic() {
  local next
  next=$(mktemp "$1.next.XXXXXXXX") || return 1
  cat > "$next" || return 1
  if [[ $1 == *.conf ]]; then chmod 0644 "$next"; fi
  mv -T "$next" "$1"
}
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
  prior_services check
  jq -e 'now-.updated|.>=0 and .<=60' "$R/run/mag-models/status.json" >/dev/null || stop 'Modellstatus veraltet'
  tool ops/install/live.sh move || stop 'Dienstprüfung fehlgeschlagen'
}
hold_marker() {
  if [[ -e $R$HOLD || -L $R$HOLD ]]; then
    [[ ! -L $R$HOLD ]] && cmp -s "$STATE/before/origin.sha256" "$R$HOLD" || stop 'Fremde Sperre'
  else atomic "$R$HOLD" < "$STATE/before/origin.sha256"; fi
}
p_recover-id() {
  confirm 'Kennung der gesicherten Maschine wiederherstellen.'
  snapshot verify
  if [[ -e $STATE/origin.json ]]; then cmp -s "$STATE/origin.json" "$STATE/before/origin.json" || stop 'origin.json beschädigt'; fi
  (cd "$STATE/before" && sha256sum --quiet -c origin.sha256)
  [[ $(identity "$STATE/before/origin.json") == intel ]]
  atomic "$STATE/origin.json" < "$STATE/before/origin.json"
  atomic "$STATE/origin.sha256" < "$STATE/before/origin.sha256"
  atomic "$STATE/before/hardware.json" < "$STATE/before/origin.json"
  identify
}
p_abort() {
  confirm 'Vorbereitung auf dem nachgewiesenen Altgerät abbrechen.'
  [[ $(hw detect | identity) == intel ]] || stop 'Identität'
  kern_idle
  if [[ -d $STATE/before ]]; then
    identify
    old_config
    [[ ! -e $STATE/converted ]] || stop 'rollback.sh old erforderlich'
    case $(phase) in
      aborted)
        if [[ -e $R$KLOCK || -e $R$ULOCK ]]; then
          cmp -s "$STATE/guard.owner" "$STATE/guard.pending" || stop 'Sperre nach Abbruch'
        fi ;;
      backed) verify_kern "$STATE/before"; snapshot restored ;;
      *) return_host ;;
    esac
  elif [[ ! -s $STATE/guard.pending || -e $STATE/done/backup || -e $STATE/origin.json || -e $R$HOLD || -e $STATE/converted || -L $STATE/before ]]; then
    stop 'Kern-Kopie fehlt'
  else
    [[ ! -L $STATE/guard.pending && $(identity "$STATE/guard.pending") == intel ]] || stop 'Identität'
    if [[ -e $STATE/guard.owner ]]; then
      cmp -s "$STATE/guard.owner" "$STATE/guard.pending" || stop 'Fremde Sperre'
    fi
  fi
  if [[ -e $R$HOLD ]]; then stop 'Sperre besteht'; fi
  if [[ -e $R$KLOCK ]]; then unlock "$KLOCK" mag-lehrer.service; fi
  if [[ -e $R$ULOCK ]]; then unlock "$ULOCK" mag-lehrer-update.service mag-lehrer-update.timer; fi
  if [[ -d $STATE/before ]]; then phase aborted; fi
  undone backup
  rm -f "$STATE/guard.owner" "$STATE/guard.pending"
}
save_host() {
  local dst=$1 u f enabled active
  for u in mag-bambu-ap.service mag-bambu.service mag-bambu-dhcp.service mag-hw-wacht.timer mag-absturz-bericht.timer; do
    enabled=no active=no
    if systemctl is-enabled --quiet "$u" 2>/dev/null; then enabled=yes; fi
    if systemctl is-active --quiet "$u"; then active=yes; fi
    echo "$u $enabled $active"
  done > "$dst/units"
  if [[ -z $R ]]; then bash "$REPO/ops/network/lan.sh" --snapshot > "$dst/lan-before"; fi
  for f in /etc/netplan/95-mag-lan.yaml "$NETPLAN" /etc/netplan/50-cloud-init.yaml /etc/mag-stack/printer.mac \
      /etc/systemd/system/mag-bambu{,-dhcp}.service /etc/systemd/system/mag-{hw-wacht,absturz-bericht}.{timer,service} \
      /etc/systemd/system/mag-bambu{,-ap}.service.d/{90-local,90-portable}.conf /usr/local/lib/mag-network/bambu.py \
      /etc/mag-stack/bambu.json /etc/modules-load.d/hw-sensors.conf /usr/local/lib/mag-hw-wacht/mag-hw-wacht.py \
      /etc/udev/rules.d/99-mag-bambu-{ap,modeswitch}.rules; do
    [[ ! -L $R$f ]] || stop "Link: $f"
    echo "$f"
    if [[ -f $R$f ]]; then
      install -d "$dst/files$(dirname "$f")"
      cp -aT "$R$f" "$dst/files$f"
    fi
  done > "$dst/managed"
}
restore_host() {
  bash "$HERE/restore-host.sh"
}

snapshot() {
  python3 -I "$HERE/snapshot.py" "$1" "${R:-/}" "${2:-$STATE/before}" || stop 'Kern-Kopie fehlt oder Hostinventar ungültig'
}
old_config() {
  local f
  for f in /etc/mag-stack/hardware.{json,env} "$LIB/models.json"; do
    if [[ -e $R$f || -e $STATE/before/files$f || -L $R$f ]]; then
      [[ ! -L $R$f ]] && cmp -s "$R$f" "$STATE/before/files$f" || stop 'anderer Prozessor oder Konfiguration: vor Freigabe rollback.sh old ausführen'
    fi
  done
  if [[ -e $STATE/converted ]]; then
    cmp -s "$STATE/returned" "$STATE/before/manifest.json" || stop 'rollback.sh old erforderlich'
  fi
}
