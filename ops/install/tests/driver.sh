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
if [[ $# == 2 ]]; then export MAG_UGREEN_ZIP=$2; fi
python3 -I "$source_dir/archive.py" --stage "$dir"
docker run --rm -i -v "$dir:/input:ro" -v "$source_dir:/src:ro" ubuntu:24.04 bash -seu <<'CONTAINER'
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y --no-install-recommends dkms linux-headers-generic build-essential python3 patch kmod
export MAG_DKMS_KERNEL
MAG_DKMS_KERNEL=$(ls /lib/modules | grep -- '-generic$' | sort -V | tail -1)
test -n "$MAG_DKMS_KERNEL"
if ! MAG_UGREEN_ZIP=/input/ugreen.zip bash /src/build.sh; then
  tail -80 /var/lib/dkms/mag-bambu-aic8800/1.0.0/build/make.log 2>/dev/null || :
  exit 1
fi
depmod "$MAG_DKMS_KERNEL"
test "$(modinfo -k "$MAG_DKMS_KERNEL" -F version aic8800_fdrv)" = 6.4.3.0
modinfo -k "$MAG_DKMS_KERNEL" -F filename aic_load_fw
echo 'UGREEN DKMS installed on Ubuntu 24.04 (not loaded)'
CONTAINER
