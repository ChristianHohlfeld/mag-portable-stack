#!/bin/bash
# Supervises s23-webrtc: restarts it within ~5s after crash. Single instance via flock.
# UDP-Ziel adaptiv (2026-12-15): Ist das Handy per LAN-adb verbunden (~/s23ctl/serial = 192.168.x.x),
# sendet s23udp an mags LAN-IP (S23_UDP_HOST) und die Bridge akzeptiert die LAN-IP des Handys
# (S23_UDP_PHONE_IP). Sonst Standard (Tailnet local). Aendert sich das Netz, wird die
# Bridge neu gestartet, aber nur wenn sie frei ist (/api/status active=false).
exec 9>"$HOME/s23ctl/webrtc-watch.lock"; flock -n 9 || exit 0
BIN=/home/chris/.local/libexec/s23-native-udp/s23-webrtc
LOG=$HOME/s23ctl/webrtc-watch.log
cd "$HOME" || exit 1
udp_env() {  # gibt "HOST PHONE" aus oder leer (= Standard Tailnet)
  local s; s=$(cut -d: -f1 "$HOME/s23ctl/serial" 2>/dev/null)
  case "$s" in
    192.168.*|10.*|172.1[6-9].*|172.2[0-9].*|172.3[01].*)
      local h; h=$(ip -4 route get "$s" 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p')
      [ -n "$h" ] && echo "$h $s";;
  esac
}
# Never fall through to addresses compiled into the private bridge.
export S23_HTTP_LISTEN=127.0.0.1:18767
export S23_ADB=/usr/bin/adb
fallback="$(tailscale ip -4) ${S23_ADB_ADDRESS%:*}"
[[ $fallback =~ ^[0-9.]+\ [0-9.]+$ ]] || exit 1
while true; do
  want=$(udp_env)
  want=${want:-$fallback}
  if ! pgrep -u "$UID" -x s23-webrtc >/dev/null; then
    echo "$(date '+%F %T') s23-webrtc not running -> start (udp: ${want:-tailnet-default})" >>"$LOG"
    S23_UDP_HOST=${want% *} S23_UDP_PHONE_IP=${want#* } setsid nohup "$BIN" >>"$HOME/s23ctl/webrtc.log" 2>&1 9>&- &
  else
    # laufende Instanz: Umgebung pruefen (auch nach Neustart dieses Watchers)
    pid=$(pgrep -u "$UID" -xo s23-webrtc)
    have=$(tr '\0' '\n' </proc/$pid/environ 2>/dev/null | awk -F= '/^S23_UDP_HOST=/{h=$2}/^S23_UDP_PHONE_IP=/{p=$2}END{if(h!="")print h" "p}')
    if [ "$have" != "$want" ] && curl -s -m2 127.0.0.1:18767/api/status | grep -q '"active":false'; then
      echo "$(date '+%F %T') udp-ziel '${have:-tailnet-default}' -> '${want:-tailnet-default}', bridge frei -> neustart" >>"$LOG"
      kill "$pid"; sleep 1; continue
    fi
  fi
  sleep 5
done
