#!/usr/bin/env bash
# Run as the owner. Build the pinned CPU runtime or, with "hip", the separate
# runtime for the MI50. Reuse a finished build for the same build profile.
set -euo pipefail
# Stay off the model cores 0-27 while the bots are running.
if [[ -z ${MAG_BUILD_PINNED:-} ]] && taskset -c "${MAG_BUILD_CPUS:-28-55}" true 2>/dev/null; then
  MAG_BUILD_PINNED=1 exec taskset -c "${MAG_BUILD_CPUS:-28-55}" nice -n 19 bash "$0" "$@"
fi
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
# shellcheck source=../host.sh
source "$ROOT/ops/host.sh"
[[ $(id -un) == "$MAG_OWNER" ]] || { echo "run as $MAG_OWNER, not $(id -un)" >&2; exit 4; }
variant=${1:-cpu}
flags=(-DGGML_HIP=OFF)
subdir=
build_profile=shutdown
case "$variant" in
  cpu) ;;
  hip)
    ROCM=$(readlink -f "$MAG_IDOL_BASE/rocm-6.3.4/current")
    [[ -x $ROCM/lib/llvm/bin/clang++ ]] || { echo 'ROCm 6.3.4 missing (ops/video/h3/rocm.sh)' >&2; exit 4; }
    export ROCM_PATH="$ROCM" HIP_PATH="$ROCM" HIP_PLATFORM=amd PATH="$ROCM/bin:$PATH"
    subdir=/hip-gfx906
    # Keep non-PIC objects and caches from older builds out of this build.
    build_profile=hip-pic-shutdown
    flags=(-DGGML_HIP=ON -DGPU_TARGETS=gfx906 -DAMDGPU_TARGETS=gfx906 -DCMAKE_HIP_ARCHITECTURES=gfx906
           -DCMAKE_POSITION_INDEPENDENT_CODE=ON -DCMAKE_HIP_FLAGS=-fPIC
           -DCMAKE_HIP_COMPILER="$ROCM/lib/llvm/bin/clang++" -DCMAKE_PREFIX_PATH="$ROCM;$ROCM/lib/cmake"
           -DCMAKE_BUILD_RPATH="$ROCM/lib" -DCMAKE_INSTALL_RPATH="$ROCM/lib") ;;
  *) exit 4 ;;
esac
REV=$(mag_render "$ROOT/ops/models/models.json" | jq -r '.runtime.rev')
DIR=$(mag_render "$ROOT/ops/models/models.json" | jq -r '.runtime.dir')
[[ $REV =~ ^[a-f0-9]{40}$ && $DIR == "$MAG_OWNER_HOME"/* ]] || exit 4
BIN="$DIR/$REV$subdir/bin/llama-server"
BINDIR=$(dirname "$BIN")
# Serialize builds of the same variant, including a manual install.
mkdir -p "$DIR"
exec 9>"$DIR/.$variant-build.lock"
flock 9
PATCHES=("$ROOT/ops/models/llama-server-shutdown.patch")
# The MI50 runtime keeps MoE experts in host RAM (GLM-5.3 IQ1_S/IQ2_XXS); its
# AVX2 dot kernels are the decode bottleneck. The CPU runtime keeps its build.
if [[ $variant == hip ]]; then PATCHES+=("$ROOT/ops/models/llama-cpu-avx2-iq1s-iq2xxs.patch"); fi
if (( ${#PATCHES[@]} == 1 )); then
  patch_hash=$(sha256sum < "${PATCHES[0]}")
else
  patch_hash=$(for p in "${PATCHES[@]}"; do sha256sum < "$p"; done | sha256sum)
fi
patch_hash=${patch_hash%% *}
if [[ -x $BIN && $(cat "$BINDIR/source-commit" 2>/dev/null || true) == "$REV" ]] &&
   [[ $(cat "$BINDIR/build-profile" 2>/dev/null || true) == "$build_profile $patch_hash" ]]; then
  echo "model runtime already built: $BIN"; exit 0
fi
SRC=$MAG_OWNER_HOME/.local/src/mag-coding-llama.cpp
if [[ $variant == hip ]]; then SRC="$SRC-hip"; fi
BUILD="$SRC/build-mag-models"
BUILD+="-$build_profile-$REV"
if [[ ! -e $SRC/.git ]]; then
  mkdir -p "$(dirname "$SRC")"
  git clone -q https://github.com/ggml-org/llama.cpp.git "$SRC"
fi
git -C "$SRC" fetch -q --no-tags origin "$REV"
git -C "$SRC" checkout -q --force --detach "$REV"
[[ $(git -C "$SRC" rev-parse HEAD) == "$REV" ]] || exit 4
for arch in GEMMA4 OPENAI_MOE; do
  grep -Fq "LLM_ARCH_$arch" "$SRC/src/llama-arch.cpp" || { echo "runtime lacks $arch" >&2; exit 4; }
done
for p in "${PATCHES[@]}"; do git -C "$SRC" apply "$p"; done
cmake -S "$SRC" -B "$BUILD" -G Ninja -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=ON \
  -DBUILD_SHARED_LIBS=OFF -DGGML_VULKAN=OFF -DGGML_CUDA=OFF \
  -DLLAMA_BUILD_UI=OFF -DLLAMA_USE_PREBUILT_UI=OFF "${flags[@]}"
cmake --build "$BUILD" -j 8 --target llama-server
"$BUILD/bin/llama-server" --version
mkdir -p "$BINDIR"
install -m 0755 "$BUILD/bin/llama-server" "$BIN.next"
mv -f "$BIN.next" "$BIN"
printf '%s\n' "$REV" > "$BINDIR/source-commit"
printf '%s %s\n' "$build_profile" "$patch_hash" > "$BINDIR/build-profile"
echo "Pinned model runtime built: $BIN"
