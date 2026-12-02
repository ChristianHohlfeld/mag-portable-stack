#!/usr/bin/env bash
# Read-only PCI inspection; optional bounded native peer tests under MAG's GPU lock.
set -euo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
mode=${1:-}
[[ $# -ge 2 && $# -le 5 && ( $mode == inspect || $mode == test ) ]] || {
  echo "Usage: bash $0 inspect|test PCI_BDF_A [PCI_BDF_B [PCI_BDF_C [PCI_BDF_D]]]" >&2
  exit 2
}
shift
inspect=(python3 -I "$ROOT/ops/models/mi50-topology.py")
if [[ $mode == inspect ]]; then
  exec "${inspect[@]}" "$@"
fi
# Native peer accesses are intentionally blocked when firmware/NUMA preconditions fail.
"${inspect[@]}" --require-ready "$@"
if [[ $# == 1 ]]; then echo "Single GPU: peer test not applicable"; exit 0; fi
source "$ROOT/ops/host.sh"
ROCM=$(readlink -f "$MAG_IDOL_BASE/rocm-6.3.4/current")
[[ -x $ROCM/lib/llvm/bin/clang++ ]] || { echo "Existing MAG ROCm missing" >&2; exit 2; }
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
"$ROCM/lib/llvm/bin/clang++" -x hip --offload-arch=gfx906 --rocm-path="$ROCM" -O2 -std=c++17 \
  "$ROOT/ops/models/mi50-peer-test.hip.cpp" -L"$ROCM/lib" -lamdhip64 -Wl,-rpath,"$ROCM/lib" -o "$tmp/peer-test"
lock=${MAG_GPU_LOCK:-/var/lib/mag-idol/gpu.lock}
# Never create locks, stop services or evict an active model.
exec 9<"$lock"
flock -n 9 || { echo "GPU busy; release it through the normal supervisor before testing" >&2; exit 2; }
exec 8<"$lock.idol"
check_priority() {
  flock -n 8 || { echo "Idol demand pending; ending peer tests" >&2; exit 2; }
  flock -u 8
}
check_priority
"${inspect[@]}" --require-ready "$@"
unset HIP_VISIBLE_DEVICES ROCR_VISIBLE_DEVICES CUDA_VISIBLE_DEVICES GPU_DEVICE_ORDINAL HSA_OVERRIDE_GFX_VERSION
devices=("$@")
pairs=0
for ((i=0;i<${#devices[@]};i++)); do
  for ((j=i+1;j<${#devices[@]};j++)); do
    check_priority
    echo "Testing ${devices[i]} <-> ${devices[j]}"
    timeout --kill-after=5s 30s "$tmp/peer-test" "${devices[i]}" "${devices[j]}"
    pairs=$((pairs+1))
  done
done
echo "PASS: $pairs GPU pairs; direct peer reads/writes in both directions. Pairwise only, not collective validation."
