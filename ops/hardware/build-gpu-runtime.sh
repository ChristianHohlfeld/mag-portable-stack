#!/usr/bin/env bash
# The pinned llama.cpp of the model server for graphics cards, run as the owner:
#   build-gpu-runtime.sh hip     MI50 (gfx906), ROCm 6.3.4 as unpacked by ops/video/h3/rocm.sh
#   build-gpu-runtime.sh cuda    Tesla M10 (Maxwell, sm_50), CUDA 12.x with g++-12
#   build-gpu-runtime.sh probe-hip|probe-cuda   only gpu_probe for that backend
# Same revision and the same patches as the CPU runtime
# (ops/models/build-runtime.sh), beside it: <runtime dir>/<rev>/<backend>/bin.
# Neither needs a card in the machine to build. Finished builds are kept.
# MAG_GPU_RUNTIME_DIR, MAG_GPU_BUILD_DIR: somewhere else (a trial build).
set -euo pipefail
ROOT=$(cd -- "$(dirname -- "$(readlink -f "${BASH_SOURCE[0]}")")/../.." && pwd)
# shellcheck source=../host.sh
source "$ROOT/ops/host.sh"
want=${1:-}; backend=${want#probe-}
[[ $backend == hip || $backend == cuda ]] || { echo 'usage: build-gpu-runtime.sh hip|cuda|probe-hip|probe-cuda' >&2; exit 4; }
if [[ -z ${MAG_BUILD_PINNED:-} ]]; then
  MAG_BUILD_PINNED=1 exec taskset -c "$MAG_BUILD_CPUS" nice -n 19 bash "$0" "$@"
fi
[[ $(id -un) == "$MAG_OWNER" ]] || { echo "run as $MAG_OWNER, not $(id -un)" >&2; exit 4; }
REV=$(jq -r '.runtime.rev' "$ROOT/ops/models/models.json")
DIR=${MAG_GPU_RUNTIME_DIR:-$(mag_render "$ROOT/ops/models/models.json" | jq -r '.runtime.dir')}
[[ $REV =~ ^[a-f0-9]{40}$ ]] || exit 4
OUT="$DIR/$REV/$backend/bin"
WORK=${MAG_GPU_BUILD_DIR:-$MAG_OWNER_HOME/.local/src/mag-gpu-runtime}
mapfile -t PATCHES < <(ls "$ROOT"/ops/models/llama-server-*.patch)
mkdir -p "$OUT" "$WORK"
exec 9>"$WORK/.lock"
flock 9

# The compilers, checked before an hour of building.
case $backend in
  hip)
    ROCM=$(readlink -f "$MAG_IDOL_BASE/rocm-6.3.4/current") || ROCM=
    [[ -x $ROCM/lib/llvm/bin/clang++ ]] || { echo 'ROCm 6.3.4 missing: run ops/video/h3/rocm.sh as the owner' >&2; exit 2; }
    compgen -G "$ROCM/lib/rocblas/library/*gfx906*" >/dev/null || { echo 'rocBLAS has no gfx906 kernels' >&2; exit 2; }
    export ROCM_PATH="$ROCM" HIP_PATH="$ROCM" HIP_PLATFORM=amd PATH="$ROCM/bin:$PATH"
    version=rocm-6.3.4
    flags=(-DGGML_HIP=ON -DGGML_CUDA=OFF -DGPU_TARGETS=gfx906 -DAMDGPU_TARGETS=gfx906 -DHIP_PLATFORM=amd
      "-DCMAKE_HIP_COMPILER=$ROCM/lib/llvm/bin/clang++" "-DCMAKE_PREFIX_PATH=$ROCM;$ROCM/lib/cmake"
      "-DCMAKE_BUILD_RPATH=$ROCM/lib" "-DCMAKE_INSTALL_RPATH=$ROCM/lib" -DCMAKE_POSITION_INDEPENDENT_CODE=ON) ;;
  cuda)
    version=$(nvcc --version 2>/dev/null | sed -n 's/.*release \([0-9.]*\),.*/\1/p')
    [[ $version == 12.* ]] || { echo "CUDA 12.x needed for the M10 (sm_50; 13 dropped it), found: ${version:-none} (apt-get install nvidia-cuda-toolkit)" >&2; exit 2; }
    host=$(command -v g++-12) || { echo 'g++-12 missing (CUDA 12.0 does not take a newer one)' >&2; exit 2; }
    version=cuda-$version
    # Only Maxwell, as finished machine code: nothing is compiled at the first
    # start, and no other card would be served by accident.
    flags=(-DGGML_CUDA=ON -DGGML_HIP=OFF -DCMAKE_CUDA_ARCHITECTURES=50 "-DCMAKE_CUDA_HOST_COMPILER=$host") ;;
esac

probe() {
  if [[ $backend == hip ]]; then
    g++ -std=c++17 -O2 -D__HIP_PLATFORM_AMD__ -DMAG_HIP -I"$ROCM/include" "$ROOT/ops/hardware/gpu_probe.cpp" \
      -L"$ROCM/lib" -lamdhip64 -Wl,-rpath,"$ROCM/lib" -o "$OUT/gpu-probe.next"
  else
    g++ -std=c++17 -O2 "$ROOT/ops/hardware/gpu_probe.cpp" -lcudart -o "$OUT/gpu-probe.next"
  fi
  mv -f "$OUT/gpu-probe.next" "$OUT/gpu-probe"
  echo "built: $OUT/gpu-probe"
}
if [[ $want == probe-* ]]; then probe; exit 0; fi

cpu=$(awk -F': *' '/^vendor_id/ {v=$2} /^cpu family/ {f=$2} /^model[ \t]*:/ {m=$2} /^$/ {exit} END {print v "-" f "-" m}' /proc/cpuinfo)
stamp="$REV $version $(cat "${PATCHES[@]}" "$ROOT/ops/hardware/gpu_probe.cpp" | sha256sum | cut -c1-64) $cpu"
if [[ -x $OUT/llama-server && -x $OUT/gpu-probe && $(cat "$OUT/build-stamp" 2>/dev/null || :) == "$stamp" ]]; then
  echo "runtime already built: $OUT/llama-server"; exit 0
fi
SRC="$WORK/llama.cpp"
[[ -e $SRC/.git ]] || git clone -q https://github.com/ggml-org/llama.cpp.git "$SRC"
git -C "$SRC" cat-file -e "$REV^{commit}" 2>/dev/null || git -C "$SRC" fetch -q --no-tags origin "$REV"
git -C "$SRC" checkout -q --force --detach "$REV"
[[ $(git -C "$SRC" rev-parse HEAD) == "$REV" ]] || exit 4
git -C "$SRC" apply "${PATCHES[@]}"
BUILD="$WORK/build-$backend-$cpu"
cmake -S "$SRC" -B "$BUILD" -G Ninja -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=OFF -DGGML_AVX2=ON -DGGML_FMA=ON \
  -DGGML_F16C=ON -DGGML_BMI2=ON -DBUILD_SHARED_LIBS=OFF -DGGML_VULKAN=OFF -DLLAMA_BUILD_UI=OFF -DLLAMA_USE_PREBUILT_UI=OFF "${flags[@]}"
cmake --build "$BUILD" -j "${MAG_BUILD_JOBS:-14}" --target llama-server
"$BUILD/bin/llama-server" --version
install -m 0755 "$BUILD/bin/llama-server" "$OUT/llama-server.next"
mv -f "$OUT/llama-server.next" "$OUT/llama-server"
probe
printf '%s\n' "$stamp" > "$OUT/build-stamp"
echo "runtime built: $OUT/llama-server ($version)"
