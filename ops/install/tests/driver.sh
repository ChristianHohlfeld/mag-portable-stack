#!/usr/bin/env bash
# Never on the deployment host. Build for Ubuntu GA in a disposable container,
# never load a module or bind host devices. Missing ZIP remains an open finding.
set -euo pipefail
[[ $EUID != 0 ]] || exit 77
if [[ $# == 0 ]]; then
  [[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]] || exit 77
else
  [[ $# == 2 && $1 == --local-zip && -f $2 ]] || exit 64
fi
dir=$(mktemp -d)
trap 'rm -rf "$dir"' EXIT
source_dir=$PWD/ops/network/ugreen
url=$(sed -n 's/^url=//p' "$source_dir/build.sh")
if [[ $# == 2 ]]; then
  cp -- "$2" "$dir/ugreen.zip"
else
  curl --retry 2 --retry-all-errors --referer https://www.lulian.cn/download/462.html --proto '=https' --proto-redir '=https' --max-time 45 -fsSL "$url" -o "$dir/ugreen.zip"
fi
echo "85d3e0d62d82f874ad3aa3fe12061658aeca570adfeccff526c055a5e6218bd6  $dir/ugreen.zip" | sha256sum -c -
docker run --rm -i -v "$dir:/var/cache/mag:ro" -v "$source_dir:/src:ro" ubuntu:24.04 bash -seu <<'CONTAINER'
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y --no-install-recommends dkms linux-headers-generic build-essential python3 patch kmod
export MAG_DKMS_KERNEL
MAG_DKMS_KERNEL=$(ls /lib/modules | grep -- '-generic$' | sort -V | tail -1)
test -n "$MAG_DKMS_KERNEL"
if ! bash /src/build.sh; then
  tail -80 /var/lib/dkms/mag-bambu-aic8800/1.0.0/build/make.log 2>/dev/null || :
  exit 1
fi
depmod "$MAG_DKMS_KERNEL"
test "$(modinfo -k "$MAG_DKMS_KERNEL" -F version aic8800_fdrv)" = 6.4.3.0
modinfo -k "$MAG_DKMS_KERNEL" -F filename aic_load_fw
echo 'UGREEN DKMS installed on Ubuntu 24.04 (not loaded)'
CONTAINER
