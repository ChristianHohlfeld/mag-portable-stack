#!/bin/bash
# stable-diffusion.cpp for HyperFlow H3 Flash on the MI50: upstream at the
# commit Video Rebirth's patch is made for, with that patch (the two-time
# embedder, low-rank layers, the six-step schedule stored in the GGUF). C++,
# no ComfyUI. Builds on cores 28-55 only, under the CPU lock. One path:
# ggml's HIP backend for gfx906, against the ROCm unpacked by rocm.sh (its
# int8 dp4a matrix kernels, the gfx906 counterpart of the workflow's INT8 path,
# and its fused rope/modulate kernels), with our own attention for gfx906
# (gfx906-kernels.patch), on all three MI50 at once (three-cards*.patch)
# -> ~/idol-mi50/h3/sd-cli-hip and h3d (the server).
set -e
CPUS=$(sed -n 's/^MAG_BUILD_CPUS=//p' /etc/mag-stack/hardware.env 2>/dev/null || :); CPUS=${CPUS:-28-55}
HERE=$(dirname "$(readlink -f "$0")")
BASE=${MAG_IDOL_BASE:-$HOME/idol-mi50}/h3
COMMIT=3be23788fc0c9f35a2c24b1211caae11d4a54dbc
PATCH_URL=https://raw.githubusercontent.com/Video-Rebirth/hyperflow-h3-flash/0767e9cd7c72bf7aa832b07ebe1cdbd5daa80295/integrations/stable-diffusion.cpp/hyperflow-two-time.patch
PATCH_SHA=607f1a5b43cf8f34c4319c255961b560f1ea740bea4857202b978dcb49d866fd
mkdir -p "$BASE"; cd "$BASE"
exec 9>"$BASE/.build.lock"
flock -n 9 || { echo 'another build is running' >&2; exit 1; }
[ -d src/.git ] || git clone -q https://github.com/leejet/stable-diffusion.cpp src
cd src
git checkout -q -f "$COMMIT"
git submodule update -q --init --recursive ggml thirdparty/libwebm thirdparty/libwebp
curl -fsSL -o ../hyperflow-two-time.patch "$PATCH_URL"
echo "$PATCH_SHA  ../hyperflow-two-time.patch" | sha256sum --quiet -c -
git clean -fdq -e build-hip
git -C ggml checkout -q -f . && git -C ggml clean -fdq
git apply ../hyperflow-two-time.patch
# Our own kernels: Sage-style attention for gfx906 (int8 Q*K^T by v_dot4, P*V by
# v_dot2_f32_f16, online softmax in fp32) behind ggml_sage_attn, and RMSNorm
# + weight + AdaLN modulation fused into one pass (rms_modulate.cu).
git apply "$HERE/gfx906-kernels.patch"
# ...and the sampler's state on disk after every step, so that a clip goes on
# after a restart from its last finished step (SD_STATE_DIR, SD_STATE_DIR_FILE).
git apply "$HERE/sample-state.patch"
# ...and H3's own special tokens (<d> </d> for spoken dialogue, ...) at their
# official ids: the built-in Qwen tokenizer does not know them.
git apply "$HERE/h3-tokenizer.patch"
# ...and in ggml: Conv3d (the VAE) as gfx906's own implicit GEMM with v_dot2_f32_f16.
git -C ggml apply "$HERE/gfx906-ggml.patch"
# ...and one clip on several cards (GGML_CUDA_MGPU=0,1,2): the graph stays on the
# first card, which hands the other two their share of every big step, the matrix
# products by tokens (in ggml) and the attention by heads (in our kernel). Each
# card holds its own copy of the weights it multiplies with, the shares follow what
# each card gets done, and every value is the one a single card computes.
git -C ggml apply "$HERE/three-cards-ggml.patch"
git apply "$HERE/three-cards.patch"
CPU="-DGGML_NATIVE=OFF -DGGML_AVX2=ON -DGGML_FMA=ON -DGGML_F16C=ON"
ROCM=$(readlink -f "${MAG_IDOL_BASE:-$HOME/idol-mi50}/rocm-6.3.4/current")
[ -x "$ROCM/lib/llvm/bin/clang++" ] || { echo 'ROCm missing: run rocm.sh first' >&2; exit 2; }
export ROCM_PATH="$ROCM" HIP_PATH="$ROCM" HIP_PLATFORM=amd PATH="$ROCM/bin:$PATH"
cmake -S . -B build-hip -G Ninja -DCMAKE_BUILD_TYPE=Release -DSD_HIPBLAS=ON -DGPU_TARGETS=gfx906 -DAMDGPU_TARGETS=gfx906 \
  -DCMAKE_HIP_COMPILER="$ROCM/lib/llvm/bin/clang++" -DCMAKE_PREFIX_PATH="$ROCM;$ROCM/lib/cmake" -DHIP_PLATFORM=amd \
  -DCMAKE_BUILD_RPATH="$ROCM/lib" -DCMAKE_INSTALL_RPATH="$ROCM/lib" $CPU
flock /tmp/mag-cpu-heavy.lock taskset -c "$CPUS" cmake --build build-hip -j 28 --target sd-cli sd-server
install -m 0755 build-hip/bin/sd-cli "$BASE/sd-cli-hip.part" && mv "$BASE/sd-cli-hip.part" "$BASE/sd-cli-hip"
# h3d (mag-h3d.service): the same build as a server that keeps H3 loaded between clips.
install -m 0755 build-hip/bin/sd-server "$BASE/h3d.part" && mv "$BASE/h3d.part" "$BASE/h3d"
echo built "$COMMIT" + hyperflow patch for HIP gfx906
