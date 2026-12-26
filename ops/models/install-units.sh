#!/usr/bin/env bash
# Refresh unit definitions independently of model configuration and runtime builds.
set -euo pipefail
here="$(cd -- "$(dirname -- "$0")" && pwd)"
# shellcheck source=../host.sh
source "$here/../host.sh"

units=${1:-/etc/systemd/system}
install_unit() {
  local source=$1 target=$2
  install -d -m 0755 "$(dirname "$target")"
  mag_render "$here/$source" > "$target.next"
  chmod 0644 "$target.next"
  mv -f "$target.next" "$target"
}

for unit in mag-modeld.service mag-model@.service mag-model-fetch@.service mag-model-cpu-build.service; do
  install_unit "$unit" "$units/$unit"
done
# One model (ops/models/models.json): Nemotron 3.5 Lightning on NUMA node 1, internal id lena.
# The launcher sets a NUMA policy, but a runtime may widen sched affinity.
# A cgroup cpuset is the hard boundary, including every worker thread.
# On another host the plan names cores and nodes (ops/hardware); on the
# reference host this changes nothing.
dropin="$units/mag-model@lena.service.d/20-cpu-numa.conf"
install_unit mag-model-lena.conf "$dropin"
sed -i -e "s/=14-27\$/=$MAG_MODEL_CPUS/" -e "s/^AllowedMemoryNodes=1\$/AllowedMemoryNodes=$MAG_MODEL_NODES/" "$dropin"
systemctl daemon-reload
