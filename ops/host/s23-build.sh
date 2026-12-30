#!/usr/bin/env bash
# Run as the owner. Never invoke deploy-mag.sh, adb push or a phone session.
set -euo pipefail
[[ $EUID != 0 ]] || exit 1
umask 077
dir=$HOME/.local/libexec/s23-native-udp
tmp=$(mktemp -d "$HOME/.s23-build.XXXXXXXX")
trap 'rm -rf "$tmp"' EXIT

server() {
  local ver=$1 sum=$2 dest=$3 file
  file=$dest
  if [[ ! -e $dest ]]; then
    file=$tmp/server
    curl -fsSL --proto '=https' --proto-redir '=https' --retry 3 \
      "https://github.com/Genymobile/scrcpy/releases/download/v$ver/scrcpy-server-v$ver" -o "$file"
  fi
  printf '%s  %s\n' "$sum" "$file" | sha256sum --strict -c -
  if [[ $file != "$dest" ]]; then
    mkdir -p "$(dirname "$dest")"
    ln "$file" "$dest"
    unlink "$file"
  fi
}

# Upstream install_release.sh checksums, different scrcpy protocols.
if [[ ${1:-} == hid ]]; then
  server 5.0.1 764eb6f79811d5211fe9df341120882ba9994c7a61b897d7bf3fb662e53bc536 "$HOME/scrcpy/scrcpy-server"
  exit
fi
[[ ${1:-} == video ]] || exit 2
server 4.1 deacb991ed2509715160ffdc7907e47b4160eb30d1566217e9047fd5b8850cae \
  "$HOME/s23ctl/tools/scrcpy-linux-x86_64-v4.1/scrcpy-server"

# Build from tracked files only. Tidy generates go.sum in the temporary tree.
git -C "$dir/src" archive 4ebcbd8d149b6de86ebbf8642ab06dbaff264d11 webrtc-bridge | tar -xf - -C "$tmp"
cd "$tmp/webrtc-bridge"
export GOTOOLCHAIN=go1.23.12
go mod tidy
go mod verify
go test ./...
gcc -O2 -Wall -Wextra -Werror -pthread native/s23udp.c -o "$tmp/s23udp-linux"
python3 -I native/integration_test.py "$tmp/s23udp-linux"
go build -trimpath -o "$tmp/s23-webrtc" .

# New build choice. The installed Android binary had no revision metadata.
# Google's archived r25c release, Linux x86_64. Use the vendor checksum and size.
curl -fsSL --proto '=https' --proto-redir '=https' --retry 3 \
  https://dl.google.com/android/repository/android-ndk-r25c-linux.zip -o "$tmp/ndk.zip"
[[ $(stat -c %s "$tmp/ndk.zip") == 531118193 ]]
printf '%s  %s\n' 53af80a1cce9144025b81c78c8cd556bff42bd0e "$tmp/ndk.zip" | sha1sum --strict -c -
unzip -q "$tmp/ndk.zip" -d "$tmp"
"$tmp/android-ndk-r25c/toolchains/llvm/prebuilt/linux-x86_64/bin/aarch64-linux-android28-clang" \
  -O3 -Wall -Wextra -Werror -pthread -fPIE -pie native/s23udp.c -o "$tmp/s23udp"
for f in s23udp s23-webrtc; do
  if [[ -e $dir/$f ]]; then cmp "$tmp/$f" "$dir/$f"
  else install -m 0700 "$tmp/$f" "$dir/$f"; fi
done
sha256sum "$dir/s23udp" "$dir/s23-webrtc"
