#!/usr/bin/env bash
set -euo pipefail
unset ROCR_VISIBLE_DEVICES GPU_DEVICE_ORDINAL
source <(sed -n '/^mag_local_pair() {/,/^}/p' "$(dirname "$0")/../models/run-mi50.sh")
sys=$(mktemp -d)
trap 'rm -rf "$sys"' EXIT
node="$sys/devices/system/node"
mkdir -p "$node"/node{0,1}
echo 0-13,28-41 > "$node/node0/cpulist"
echo 14-27,42-55 > "$node/node1/cpulist"
for bus in 05 08 83; do
  dir="$sys/bus/pci/devices/0000:$bus:00.0"
  mkdir -p "$dir"
  echo 0x1002 > "$dir/vendor"
  echo 0 > "$dir/numa_node"
done
echo 1 > "$dir/numa_node"
mag_local_pair "$sys" 28-55 0
mag_local_pair "$sys" 28-55 0,1
if mag_local_pair "$sys" 28-55 2 || mag_local_pair "$sys" 42-55 0; then exit 1; fi
echo 0 > "$dir/numa_node"
if mag_local_pair "$sys" 28-55 0; then exit 1; fi
