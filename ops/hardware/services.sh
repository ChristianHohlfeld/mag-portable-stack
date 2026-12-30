# shellcheck shell=bash
# Separate snapshots. Failure to contact a manager is not an inactive unit.
owner_ctl() {
  if [[ -n $R ]]; then systemctl "$@"; return; fi
  source "$REPO/ops/host.sh"
  local uid
  uid=$(id -u "$MAG_OWNER") || return 1
  [[ -S /run/user/$uid/bus ]] || stop 'Benutzer-Manager fehlt'
  sudo -Hu "$MAG_OWNER" env "XDG_RUNTIME_DIR=/run/user/$uid" systemctl --user "$@"
}
snapshot_units() {
  local manager=$1 dest=$2 u rc
  shift 2
  : > "$dest"
  : > "$dest.off"
  for u in "$@"; do
    if "$manager" is-active --quiet "$u"; then echo "$u" >> "$dest"
    else
      rc=$?
      [[ $rc == 3 || $rc == 4 ]] || stop "Dienststatus unbekannt: $u"
      echo "$u" >> "$dest.off"
    fi
  done
}
capture_services() {
  snapshot_units systemctl "$1/active" mag-{idol,h3d,120,audit-gateway,audit-webproxy,browser-webrtc,stt}.service \
    gitea.service nginx.service tailscaled.service mag-s23-local.service s23-ws.service s23-{api,public,native-udp,reconnect}.service \
    s23-adb-watch.timer mag-hw-wacht.timer mag-absturz-bericht.timer
  snapshot_units owner_ctl "$1/user-active" bambu-gateway.service s23-{frames,vision-model,watch}.service s23d.service
}
service_health() {
  local url=
  case $1 in
    bambu-gateway.service) url=4844/api/health ;;
    s23-vision-model.service) url=8711/health ;;
    s23-native-udp.service) url=18767/health ;;
    s23-api.service) url=8700/health ;;
    *) return 0 ;;
  esac
  curl --noproxy '*' -fsS --retry 5 --retry-connrefused --retry-delay 2 --max-time 10 -o /dev/null \
    "http://127.0.0.1:$url" || stop "$1 Healthcheck fehlgeschlagen"
}
prior_services() {
  local mode=$1 scope u manager file
  for scope in system user; do
    file="$STATE/before/active" manager=systemctl
    if [[ $scope == user ]]; then file="$STATE/before/user-active"; manager=owner_ctl; fi
    [[ -f $file && -f $file.off ]] || stop 'Dienstinventar fehlt'
    while read -r u; do
      [[ -n $u ]] || continue
      if [[ $mode == restore ]] && ! "$manager" is-active --quiet "$u"; then
        "$manager" start "$u" || stop "$u startet nicht"
      fi
      "$manager" is-active --quiet "$u" || stop "$u zuvor aktiv, jetzt inaktiv"
      service_health "$u"
    done < "$file"
  done
}
