#!/usr/bin/env bash
# Explicit build only; no deploy hook, sudo, ROCm changes or downloads of weights.
set -euo pipefail
if [[ -z ${MAG_BUILD_PINNED:-} ]] && taskset -c "${MAG_BUILD_CPUS:-28-55}" true 2>/dev/null; then
  MAG_BUILD_PINNED=1 exec taskset -c "${MAG_BUILD_CPUS:-28-55}" nice -n 19 bash "$0" "$@"
fi
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
source "$ROOT/ops/host.sh"
[[ $(id -un) == "$MAG_OWNER" && $# -le 1 ]] || exit 78
MODE=${1:-runtime}
[[ $MODE == runtime || $MODE == --parity ]] || exit 64
REV=38f1b77fdf4230abe6cffd8d6ea2a4b59ec01dda
GGML=3cf03257f219afbe7334045ff7c6a06ac68c627d
ROCM=$(readlink -f "$MAG_IDOL_BASE/rocm-6.3.4/current")
[[ -x $ROCM/lib/llvm/bin/clang++ ]] || { echo "Existing MAG ROCm 6.3.4 missing" >&2; exit 78; }
DIR=$(mag_render "$ROOT/ops/models/models.json" | jq -r '.runtime.dir')
[[ $DIR == "$MAG_OWNER_HOME"/* ]] || exit 78
OUT="$DIR/$REV/maya-gfx906"
mkdir -p "$OUT"
exec 9>"$OUT/.build.lock"
flock 9
# Never trust a ready marker alone, and never reset a modified source checkout.
verify_checkout() {
  local url=$1 rev=$2 dir=$3
  [[ -d $dir/.git && ! -L $dir ]] || return 78
  [[ $(git -C "$dir" remote get-url origin) == "$url" ]] || return 78
  [[ $(git -C "$dir" rev-parse HEAD) == "$rev" ]] || return 78
  git -C "$dir" diff --quiet HEAD -- || return 78
}
MAYA_URL=https://github.com/mw00/project-maya.git
GGML_URL=https://github.com/ggml-org/llama.cpp.git
if [[ -e $OUT/ready || -L $OUT/ready ]]; then
  [[ -f $OUT/ready && ! -L $OUT/ready && $(<"$OUT/ready") == "$REV" &&
     -f $OUT/rocm-path && $(<"$OUT/rocm-path") == "$ROCM" &&
     -x $OUT/build/maya && -x $OUT/peer-test && -x $OUT/hip-inventory ]] || {
    echo "Incomplete or incompatible ready runtime; preserve it for operator review." >&2; exit 78;
  }
  verify_checkout "$MAYA_URL" "$REV" "$OUT/src"
  verify_checkout "$GGML_URL" "$GGML" "$OUT/ggml"
  if [[ $MODE == runtime ]]; then
    echo "Pinned Maya already built; do not overwrite a running runtime"
    exit 0
  fi
elif [[ $MODE == --parity ]]; then
  echo "Build the pinned runtime before its separate parity targets" >&2; exit 78
fi
# A failed fetch in an otherwise empty, unborn checkout can be resumed safely.
# Do not delete, reset, or replace a checkout containing local work.
checkout() {
  local url=$1 rev=$2 dir=$3
  [[ ! -L $dir ]] || return 78
  if [[ ! -d $dir/.git ]]; then
    if [[ -e $dir ]]; then
      [[ -d $dir && -z $(find "$dir" -mindepth 1 -maxdepth 1 -print -quit) ]] || return 78
    fi
    git init -q "$dir"
  fi
  if ! git -C "$dir" rev-parse --verify HEAD >/dev/null 2>&1; then
    [[ -z $(git -C "$dir" status --porcelain --untracked-files=all) ]] || return 78
    if [[ -z $(git -C "$dir" remote) ]]; then
      git -C "$dir" remote add origin "$url"
    fi
    [[ $(git -C "$dir" remote get-url origin) == "$url" ]] || return 78
    git -C "$dir" fetch --depth=1 origin "$rev"
    [[ $(git -C "$dir" rev-parse FETCH_HEAD) == "$rev" ]] || return 78
    git -C "$dir" checkout --detach "$rev"
  fi
  verify_checkout "$url" "$rev" "$dir"
}
checkout "$MAYA_URL" "$REV" "$OUT/src"
checkout "$GGML_URL" "$GGML" "$OUT/ggml"
export ROCM_PATH="$ROCM" HIP_PATH="$ROCM" PATH="$ROCM/bin:$PATH"
# On Broadwell, native CPU selection includes AVX2, not AVX-512.
BUILD="$OUT/build"
TESTS=OFF
if [[ $MODE == --parity ]]; then
  BUILD="$OUT/parity-build"
  TESTS=ON
fi
cmake -S "$OUT/src" -B "$BUILD" -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DMAYA_ENABLE_HIP=ON -DMAYA_ENABLE_CUDA=OFF -DMAYA_PREFILL_MMQ=ON \
  -DMAYA_NATIVE_EXPERTS=ON -DMAYA_GGML_DIR="$OUT/ggml" -DMAYA_BUILD_TESTS="$TESTS" \
  -DCMAKE_HIP_ARCHITECTURES=gfx906 -DCMAKE_HIP_COMPILER="$ROCM/lib/llvm/bin/clang++" \
  -DCMAKE_PREFIX_PATH="$ROCM;$ROCM/lib/cmake" -DCMAKE_BUILD_RPATH="$ROCM/lib"
if [[ $MODE == --parity ]]; then
  # The same pinned sources/toolchain, but a separate build directory so an
  # already-ready engine is never relinked while production may be using it.
  cmake --build "$BUILD" -j "${MAG_BUILD_JOBS:-8}" --target \
    hip_intrinsics hip_expert_kernel_bench glm_mv_bench glm_attn_bench \
    hip_prefill_mmq_parity hip_expert_cache_staging hip_glm_handoff hip_prefill_native_batch
  # Separate test executable: never relink the ready native runtime.
  "$ROCM/lib/llvm/bin/clang++" -x hip --offload-arch=gfx906 --rocm-path="$ROCM" -O2 -std=c++17 \
    "$ROOT/ops/models/mi50-peer-test.hip.cpp" -L"$ROCM/lib" -lamdhip64 -Wl,-rpath,"$ROCM/lib" -o "$BUILD/.staged-test.next"
  mv -fT -- "$BUILD/.staged-test.next" "$BUILD/staged-test"
  exit 0
fi
cmake --build "$BUILD" --target maya -j "${MAG_BUILD_JOBS:-8}"
"$ROCM/lib/llvm/bin/clang++" -x hip --offload-arch=gfx906 --rocm-path="$ROCM" -O2 -std=c++17 \
  "$ROOT/ops/models/mi50-peer-test.hip.cpp" -L"$ROCM/lib" -lamdhip64 -Wl,-rpath,"$ROCM/lib" -o "$OUT/peer-test"
"${ROCM}/lib/llvm/bin/clang++" --rocm-path="$ROCM" -D__HIP_PLATFORM_AMD__=1 -I"$ROCM/include" -O2 -std=c++17 \
  "$ROOT/ops/models/mi50-hip-inventory.cpp" -L"$ROCM/lib" -lamdhip64 -Wl,-rpath,"$ROCM/lib" -o "$OUT/hip-inventory"
# Do not install unreviewed Python packages automatically. A dedicated venv
# must be provisioned by the operator; never use Idol's Python environment.
printf '%s\n' "$ROCM" > "$OUT/rocm-path"
printf '%s\n' "$REV" > "$OUT/.ready.next"
mv -fT -- "$OUT/.ready.next" "$OUT/ready"
echo "Maya gfx906 candidate built at $OUT (NOT deployed). HIP/model parity and API acceptance still required."
