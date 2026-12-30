#!/usr/bin/env bash
# Build as chris, never execute a user checkout as root. No edits to existing
# data, VM images, phone pairing, access tokens or production routing.
set -euo pipefail
[[ $EUID == 0 && ! -e /run/mag-lehrer-exclusive.json && ! -e /etc/mag-stack/hardware-hold && ! -e /etc/mag-stack/kern-hold ]] || exit 75
here=$(cd -- "$(dirname -- "$0")" && pwd)
home=/home/chris
uid=$(id -u chris)
user() { sudo -Hu chris env XDG_RUNTIME_DIR="/run/user/$uid" PATH=/usr/local/bin:/usr/bin:/bin:/snap/bin "$@"; }
manager() { user systemctl --user "$@"; }
loginctl enable-linger chris
systemctl start "user@$uid.service"
user mkdir -p "$home/.config/systemd/user"
checkout() {
  local where=$1 remote=$2 commit=$3
  if ! user test -d "$where/.git" || ! user git -C "$where" rev-parse --verify HEAD >/dev/null 2>&1; then
    user git init -q "$where"
    user git -C "$where" fetch --no-tags --depth=1 "https://github.com/$remote.git" "$commit"
    user git -C "$where" checkout --detach "$commit"
  fi
  [[ $(user git -C "$where" rev-parse HEAD) == "$commit" ]]
  user git -C "$where" diff --quiet "$commit" --
}
case $1 in
  gateway)
    dir=$home/bambu-gateway
    user mkdir -p "$dir/data"
    [[ -e $dir/env ]] || user install -m 0600 "$here/../install/templates/bambu-gateway.env" "$dir/env"
    checkout "$dir/src" leolobato/bambu-gateway 135d90bcaa9e08e34f89ea2703ed89203c20ac8e
    user python3 -m venv "$dir/venv"
    user "$dir/venv/bin/pip" install -r "$dir/src/requirements.txt"
    user npm install --no-audit --no-fund --prefix "$dir/node" node@22.16.0
    user bash -ec 'export PATH="$1/node/node_modules/.bin:$PATH"; cd "$1/src/web"; npm install --no-audit --no-fund --include=optional --no-save; npm run build' _ "$dir"
    user test -s "$dir/src/app/static/dist/index.html"
    user install -m 0644 "$here/user/bambu-gateway.service" "$home/.config/systemd/user/"
    manager daemon-reload
    for f in "$dir/env" "$dir/data/printers.json"; do
      [[ -s $f && ! -L $f && $(stat -c '%u:%a' "$f") == "$uid:600" ]] || { echo "Provision $f (chris 0600)"; exit 1; }
    done
    grep -qx 'SERVER_HOST=127.0.0.1' "$dir/env"
    grep -qx 'SERVER_PORT=4844' "$dir/env"
    user jq -e 'length>0 and all(.[];(.access_code|length)>0 and (.serial|length)>0 and .ip=="192.168.237.10")' "$dir/data/printers.json" >/dev/null
    manager enable --now bambu-gateway.service
    curl --noproxy '*' -fsS --retry 8 --retry-connrefused --retry-delay 2 --max-time 10 -o /dev/null http://127.0.0.1:4844/api/health
    ;;
  phone)
    cfg=/etc/mag-stack/s23.env
    [[ -s $cfg && ! -L $cfg && $(stat -c '%u:%a' "$cfg") == 0:600 ]] || { echo "Provision $cfg"; exit 1; }
    grep -Eq '^S23_PHONE_SERIAL=[[:alnum:]-]+$' "$cfg"
    grep -Eq '^S23_ADB_ADDRESS=[0-9.]+:[0-9]+$' "$cfg"
    user python3 -m venv "$home/s23venv"
    user "$home/s23venv/bin/pip" install 'uiautomator2>=3,<4' fastapi==0.115.6 uvicorn==0.34.0 'Pillow>=11'
    for f in "$here"/phone/*/*.{py,sh}; do
      [[ -f $f ]] || continue
      user install -D -m 0700 "$f" "$home/${f#"$here/phone/"}"
    done
    user bash -ec 'umask 077; set -C; [[ -e ~/s23pub/token ]] || openssl rand -hex 32 > ~/s23pub/token'
    install -m 0644 "$here"/../../devices/s23/systemd/s23-*.service "$here"/system/*.{service,timer} /etc/systemd/system/
    for u in s23-api s23-reconnect s23-native-udp; do
      install -d /etc/systemd/system/$u.service.d
      printf '[Service]\nUMask=0077\nEnvironmentFile=%s\n' "$cfg" > "/etc/systemd/system/$u.service.d/80-profile.conf"
    done
    user install -m 0644 "$here"/user/{s23*,open-terminal}.service "$home/.config/systemd/user/"
    systemctl daemon-reload
    manager daemon-reload
    systemctl enable --now s23-reconnect.service s23-adb-watch.timer s23-api.service s23-frame-api.service s23-public.service
    manager enable --now s23-frames.service
    ;;
  video)
    dir=$home/.local/libexec/s23-native-udp
    user mkdir -p "$dir"
    checkout "$dir/src" ChristianHohlfeld/mag-s23-remote 4ebcbd8d149b6de86ebbf8642ab06dbaff264d11
    user bash -ec 'cd "$1/src/webrtc-bridge"; go build -mod=mod -trimpath -o "$1/s23-webrtc" .' _ "$dir"
    systemctl enable --now s23-native-udp.service
    ;;
  vision)
    # SHA-256 lock for model.gguf and mmproj.gguf. No unknown weight or GPU.
    [[ -e /etc/mag-stack/s23-vision.json ]] || install -m 0644 "$here/../install/templates/s23-vision.json" /etc/mag-stack/
    user python3 -I "$here/vision.py"
    jq -e '.model.backend=="cpu" and (.kern|length)==2' /etc/mag-stack/hardware.json >/dev/null
    manager enable --now s23-vision-model.service s23-watch.service
    ;;
  check)
    for u in mag-hw-wacht.timer mag-absturz-bericht.timer s23-api.service s23-reconnect.service s23-frame-api.service s23-public.service s23-adb-watch.timer s23-native-udp.service; do
      systemctl is-active --quiet "$u" || { echo "$u inactive"; exit 1; }
    done
    for u in bambu-gateway s23-frames s23-vision-model s23-watch; do
      manager is-active --quiet "$u.service" || { echo "$u inactive"; exit 1; }
    done
    for url in 4844/api/health 18767/health 8711/health 8710/status; do
      curl --noproxy '*' -fsS --max-time 12 -o /dev/null "http://127.0.0.1:$url"
    done
    ;;
  *) exit 2 ;;
esac
