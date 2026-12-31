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
# checkout DIR REMOTE COMMIT [PATCH]: the pinned source, with PATCH exactly
# the pinned source plus this repository's patch and nothing else.
# MAG_SOURCE_BUNDLES names a directory with <repository>.bundle files for a
# host without access to a private repository (docs/REBUILD.md).
checkout() {
  local where=$1 remote=$2 commit=$3 patch=${4:-} from
  from=https://github.com/$remote.git
  if [[ -n ${MAG_SOURCE_BUNDLES:-} && -f $MAG_SOURCE_BUNDLES/${remote##*/}.bundle ]]; then
    from=$MAG_SOURCE_BUNDLES/${remote##*/}.bundle
  fi
  if ! user test -d "$where/.git" || ! user git -C "$where" rev-parse --verify HEAD >/dev/null 2>&1; then
    user git init -q "$where"
    if [[ $from == *.bundle ]]; then user git -C "$where" fetch --no-tags "$from" '+refs/*:refs/bundle/*'
    else user git -C "$where" fetch --no-tags --depth=1 "$from" "$commit"; fi
    user git -C "$where" checkout --detach "$commit"
    if [[ -n $patch ]]; then user git -C "$where" apply "$patch"; fi
  fi
  [[ $(user git -C "$where" rev-parse HEAD) == "$commit" ]]
  if [[ -z $patch ]]; then
    user git -C "$where" diff --quiet "$commit" --
  else
    [[ $(user git -C "$where" diff "$commit" -- | git patch-id --stable | cut -d' ' -f1) == "$(git patch-id --stable < "$patch" | cut -d' ' -f1)" ]] ||
      { echo "$where differs from the pinned source with ${patch##*/}"; exit 1; }
  fi
}
case $1 in
  gateway)
    bash "$here/firewall.sh" install
    dir=$home/bambu-gateway
    user mkdir -p "$dir/data"
    [[ -e $dir/env ]] || user install -m 0600 "$here/../install/templates/bambu-gateway.env" "$dir/env"
    commit=135d90bcaa9e08e34f89ea2703ed89203c20ac8e
    # A gateway that was set up by hand from the same source is taken over as
    # it is: Git learns the pinned commit, no file of the gateway is written.
    # The check below then holds it to the pinned source like a fresh one.
    if user test -d "$dir/src/app" && ! user test -e "$dir/src/.git"; then
      user git init -q "$dir/src"
      user git -C "$dir/src" fetch --no-tags --depth=1 https://github.com/leolobato/bambu-gateway.git "$commit"
      user git -C "$dir/src" update-ref --no-deref HEAD "$commit"
      user git -C "$dir/src" read-tree "$commit"
    fi
    # parse-3mf.patch: without a slicer service the gateway reads a sliced
    # 3MF itself; upstream refuses to start such a print.
    checkout "$dir/src" leolobato/bambu-gateway "$commit" "$here/gateway/parse-3mf.patch"
    user test -x "$dir/venv/bin/python" || user python3 -m venv "$dir/venv"
    user "$dir/venv/bin/pip" install -r "$dir/src/requirements.txt"
    if ! user test -s "$dir/src/app/static/dist/index.html"; then
      user npm install --no-audit --no-fund --prefix "$dir/node" node@22.16.0
      user bash -ec 'export PATH="$1/node/node_modules/.bin:$PATH"; cd "$1/src/web"; npm install --no-audit --no-fund --include=optional --no-save; npm run build' _ "$dir"
    fi
    user test -s "$dir/src/app/static/dist/index.html"
    user install -m 0644 "$here/user/bambu-gateway.service" "$home/.config/systemd/user/"
    manager daemon-reload
    for f in "$dir/env" "$dir/data/printers.json"; do
      [[ -s $f && ! -L $f && $(stat -c '%u:%a' "$f") == "$uid:600" ]] || { echo "Provision $f (chris 0600)"; exit 1; }
    done
    [[ -f /etc/mag-stack/gateway-firewall-reviewed ]] || { echo 'Review TCP 4844 and UDP 2021 access first (docs/REBUILD.md)'; exit 1; }
    grep -qx 'SERVER_HOST=0.0.0.0' "$dir/env"
    grep -qx 'SERVER_PORT=4844' "$dir/env"
    # A printer is on MAG-BAMBU (192.168.237.10), in the house network, or has no address yet.
    user jq -e 'length>0 and all(.[];(.serial|length)>0 and (.ip|test("^(|(10|192[.]168|172[.](1[6-9]|2[0-9]|3[01]))([.][0-9]{1,3}){2,3})$")))' "$dir/data/printers.json" >/dev/null ||
      { echo "Check serial and address of every printer in $dir/data/printers.json"; exit 1; }
    manager enable --now bambu-gateway.service
    curl --noproxy '*' -fsS --retry 8 --retry-connrefused --retry-delay 2 --max-time 10 -o /dev/null http://127.0.0.1:4844/api/health
    ;;
  phone)
    cfg=/etc/mag-stack/s23.env
    [[ -s $cfg && ! -L $cfg && $(stat -c '%u:%a' "$cfg") == 0:600 ]] || { echo "Provision $cfg"; exit 1; }
    python3 -I "$here/check-phone.py"
    [[ -f /etc/mag-stack/s23-acl-reviewed ]] || { echo 'Review tailnet ACLs for 8443 (docs/REBUILD.md)'; exit 1; }
    # Restrict local control ports before even the first API starts.
    [[ $uid =~ ^[1-9][0-9]*$ ]]
    sed "s/@OWNER_UID@/$uid/g" "$here/s23-local.nft.in" > /etc/mag-stack/s23-local.nft
    nft -c -f /etc/mag-stack/s23-local.nft
    for private in s23ctl s23pub s23hid s23-vision .local/src/s23-agent-control .local/libexec/s23-native-udp; do
      user install -d -m 0700 "$home/$private"
    done
    user mkdir -p "$home/platform-tools"
    if ! user test -e "$home/platform-tools/adb"; then user ln -s /usr/bin/adb "$home/platform-tools/adb"; fi
    user python3 -m venv "$home/s23venv"
    user "$home/s23venv/bin/pip" install 'uiautomator2>=3,<4' fastapi==0.115.6 uvicorn==0.34.0 av==19.0.1 Pillow==12.3.0
    for f in "$here"/phone/*/*.{py,sh}; do
      [[ -f $f ]] || continue
      user python3 -I "$here/copy-local.py" "$f" "$home/${f#"$here/phone/"}"
    done
    src=$home/.local/src/s23-agent-control
    checkout "$src" ChristianHohlfeld/s23-agent-control 82d1506f41b968ff3840c68054fadbe19ebfb6f1
    user python3 -I "$here/restore-phone.py" "$src/scripts/mag"
    user bash "$here/s23-build.sh" hid
    user bash -ec 'umask 077; set -C; [[ -e ~/s23pub/token ]] || openssl rand -hex 32 > ~/s23pub/token'
    user bash -ec '[[ -f ~/s23pub/token && ! -L ~/s23pub/token && -O ~/s23pub/token && $(stat -c %a ~/s23pub/token) == 600 ]]'
    install -m 0644 "$here"/../../devices/s23/systemd/s23-*.service "$here"/system/*.{service,timer} /etc/systemd/system/
    for u in s23-api s23-reconnect s23-native-udp s23-adb-watch s23-public s23-ws; do
      install -d /etc/systemd/system/$u.service.d
      {
        printf '[Unit]\nRequires=mag-s23-local.service\nAfter=mag-s23-local.service\n'
        printf '[Service]\nUMask=0077\nEnvironment=NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost\n'
        case "$u" in
          s23-api|s23-reconnect|s23-native-udp) printf 'EnvironmentFile=%s\n' "$cfg" ;;
        esac
      } > "/etc/systemd/system/$u.service.d/80-profile.conf"
    done
    user install -m 0644 "$here"/user/{s23*,open-terminal}.service "$home/.config/systemd/user/"
    systemctl daemon-reload
    manager daemon-reload
    bash "$here/firewall.sh" install
    bash "$here/firewall.sh" check
    systemctl enable --now s23-reconnect.service s23-adb-watch.timer s23-api.service s23-public.service
    manager enable --now s23-frames.service
    ;;
  video)
    python3 -I "$here/check-phone.py"
    dir=$home/.local/libexec/s23-native-udp
    user mkdir -p "$dir"
    checkout "$dir/src" ChristianHohlfeld/mag-s23-remote 4ebcbd8d149b6de86ebbf8642ab06dbaff264d11
    user bash "$here/s23-build.sh" video
    systemctl enable --now s23-native-udp.service
    ;;
  vision)
    # SHA-256 lock for model.gguf and mmproj.gguf. No unknown weight or GPU.
    [[ -e /etc/mag-stack/s23-vision.json ]] || install -m 0644 "$here/../install/templates/s23-vision.json" /etc/mag-stack/
    cmp "$here/../install/templates/s23-vision.json" /etc/mag-stack/s23-vision.json
    user python3 -I "$here/vision.py"
    rt=$home/.local/mag-coding-rt/3f8af15a76ac8675812e856da45454bafc90f12c
    if ! user test -e "$rt/hip-gfx906"; then user ln -s hip "$rt/hip-gfx906"; fi
    user test -x "$rt/hip-gfx906/bin/llama-server"
    jq -e '.model.backend=="cpu" and (.kern|length)==2' /etc/mag-stack/hardware.json >/dev/null
    manager enable --now s23-vision-model.service s23-watch.service
    ;;
  check)
    python3 -I "$here/check-phone.py"
    bash "$here/firewall.sh" check
    for u in mag-hw-wacht.timer mag-absturz-bericht.timer mag-s23-local.service s23-api.service s23-reconnect.service s23-public.service s23-adb-watch.timer s23-native-udp.service; do
      systemctl is-active --quiet "$u" || { echo "$u inactive"; exit 1; }
    done
    for u in bambu-gateway s23-frames s23-vision-model s23-watch; do
      manager is-active --quiet "$u.service" || { echo "$u inactive"; exit 1; }
    done
    user test -x "$home/.local/libexec/s23-native-udp/s23udp"
    user test -s "$home/s23ctl/serial" || { echo 'Verify S23 pairing as chris'; exit 1; }
    target=$(user cat "$home/s23ctl/serial")
    [[ $(user adb -s "$target" get-state) == device ]]
    [[ $(user adb -s "$target" shell getprop ro.serialno) == "$(sed -n 's/^S23_PHONE_SERIAL=//p' /etc/mag-stack/s23.env)" ]]
    ss -H -4ltn 'sport = :4844' | grep -F '0.0.0.0:4844' >/dev/null
    ss -H -4lun 'sport = :2021' | grep -F '0.0.0.0:2021' >/dev/null
    bash "$here/../install/live.sh" epyc
    for url in 4844/api/health 18767/health 8711/health; do
      curl --noproxy '*' -fsS --max-time 12 -o /dev/null "http://127.0.0.1:$url"
    done
    ;;
  *) exit 2 ;;
esac
