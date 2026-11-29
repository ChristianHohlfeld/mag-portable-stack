#!/bin/bash
# Isolated pi-H3 upstream experiment. Never called by deploy/install.
# No production binaries, model files, services or GPU jobs are changed.
set -euo pipefail
HERE=$(dirname "$(readlink -f "$0")")
BASE=$(realpath -m "${MAG_IDOL_BASE:-$HOME/idol-mi50}")
LAB="$BASE/pi-h3-experiment"
REV=b3319c02f7a7cd724fb17aa4463f03ce981aa886
MODE=${1:-}
case "$MODE" in source|patch-check|build|fetch|prepare|check) ;; *) echo "usage: bash $0 source|patch-check|build|fetch|prepare|check" >&2; exit 2;; esac
if [[ $(id -u) == 0 ]]; then echo "Run as MAG owner, not root." >&2; exit 2; fi
mkdir -p "$LAB"
exec 9>"$LAB/.lock"
flock -n 9 || { echo "pi-H3 experiment already running" >&2; exit 1; }
SRC="$LAB/src"
WEIGHTS="$LAB/weights"
OLD="$BASE/weights/hyperflow-h3"
BUILD="$LAB/build-hip"
DGL="$LAB/pi-h3.dgl"
ROCM="$BASE/rocm-6.3.4/current"
source_checkout() {
    if [[ ! -d "$SRC/.git" ]]; then
        git clone --no-checkout https://github.com/leejet/stable-diffusion.cpp "$SRC"
        git -C "$SRC" checkout --detach "$REV"
    fi
    [[ $(git -C "$SRC" rev-parse HEAD) == "$REV" ]] || { echo "Wrong experiment source revision" >&2; exit 2; }
    git -C "$SRC" diff --quiet && git -C "$SRC" diff --cached --quiet || { echo "Experiment checkout modified; refusing to build" >&2; exit 2; }
    git -C "$SRC" submodule update --init --recursive
}
fetch_one() {
    local name=$1 hash=$2 url=$3
    if [[ ! -f "$WEIGHTS/$name" ]]; then
        curl --fail --location --retry 5 --retry-delay 5 -C - -o "$WEIGHTS/$name.part" "$url"
        printf '%s  %s\n' "$hash" "$WEIGHTS/$name.part" | sha256sum --check --status
        mv "$WEIGHTS/$name.part" "$WEIGHTS/$name"
    fi
    printf '%s  %s\n' "$hash" "$WEIGHTS/$name" | sha256sum --check --status || { echo "SHA256 mismatch: $name" >&2; exit 3; }
}
verify_one() {
    printf '%s  %s\n' "$1" "$2" | sha256sum --check --status || { echo "Missing or invalid: $2" >&2; exit 3; }
}
MODEL_HASH=dd948e08ad0ba3c71bd42f368e283dd82e790f5122a63b276e22a3e0283d0c10
ADAPTER_HASH=2dcdbb193f08755e0efb5f3b07585a988e30eb1c38c25283d30635ccf3d6e07f
case "$MODE" in
source) source_checkout;;
patch-check)
    source_checkout
    # Independent applicability checks only; never apply old patches to the candidate.
    failed=0
    for patch in gfx906-kernels.patch sample-state.patch h3-tokenizer.patch; do
        echo "== $patch"
        git -C "$SRC" apply --check "$HERE/$patch" || failed=1
    done
    echo "== gfx906-ggml.patch"
    git -C "$SRC/ggml" apply --check "$HERE/gfx906-ggml.patch" || failed=1
    exit "$failed";;
build)
    source_checkout
    ROCM=$(readlink -f "$ROCM")
    [[ -x "$ROCM/lib/llvm/bin/clang++" ]] || { echo "Existing MAG ROCm 6.3.4 required" >&2; exit 2; }
    export ROCM_PATH="$ROCM" HIP_PATH="$ROCM" HIP_PLATFORM=amd PATH="$ROCM/bin:$PATH"
    # Keep compilation on MAG's heavy-work CPUs and use its existing lock.
    flock /tmp/mag-cpu-heavy.lock taskset -c 28-55 bash -c '
      set -e
      cmake -S "$1" -B "$2" -G Ninja -DCMAKE_BUILD_TYPE=Release -DSD_HIPBLAS=ON \
        -DGPU_TARGETS=gfx906 -DAMDGPU_TARGETS=gfx906 -DCMAKE_HIP_COMPILER="$3/lib/llvm/bin/clang++" \
        -DCMAKE_PREFIX_PATH="$3;$3/lib/cmake" -DHIP_PLATFORM=amd -DCMAKE_BUILD_RPATH="$3/lib" \
        -DGGML_NATIVE=OFF -DGGML_AVX2=ON -DGGML_FMA=ON -DGGML_F16C=ON
      cmake --build "$2" -j 28 --target sd-cli
    ' _ "$SRC" "$BUILD" "$ROCM"
    [[ -x "$BUILD/bin/sd-cli" ]]
    echo "Stock HIP candidate built; not a port of MAG patches.";;
fetch)
    [[ ${MAG_PI_H3_LICENSE_CONFIRMED:-} == yes ]] || { echo "Confirm personal licence covers pi-H3 before fetching: MAG_PI_H3_LICENSE_CONFIRMED=yes" >&2; exit 2; }
    mkdir -p "$WEIGHTS"
    fetch_one pruned.gguf "$MODEL_HASH" https://huggingface.co/leejet/MiniMax-H3-GGUF/resolve/65ae93f/minimax_h3_fl2va_pruned-Q4_K_M.gguf
    fetch_one adapter.safetensors "$ADAPTER_HASH" https://huggingface.co/Lakonik/pi-H3/resolve/9114cb2/pi_h3_4step_adapter/diffusion_pytorch_model.safetensors;;
prepare)
    source_checkout
    verify_one "$MODEL_HASH" "$WEIGHTS/pruned.gguf"
    verify_one "$ADAPTER_HASH" "$WEIGHTS/adapter.safetensors"
    verify_one 11e6efe70a57ce7f4838c47bdbd1a1c4b8ce10e2b7747f1b065990b70f4b05fc "$OLD/text_encoder.gguf"
    verify_one 7c1f131492e7eddacaac9069a61b81bdd39de5cc96561e677c5eab1cdce5e522 "$OLD/video_vae.safetensors"
    verify_one 8e505d95dd1561d47abd43d4238fd40d9bb1ae9e147ed0a4cba778d76ae4db48 "$OLD/audio_vae.safetensors"
    python3 "$HERE/pi-h3-prepare.py" "$SRC/docs/dgl/minimax_h3/pi-h3-text-to-av.dgl" "$LAB" "$OLD";;
check)
    [[ -x "$BUILD/bin/sd-cli" && -f "$DGL" ]] || { echo "Run build and prepare first" >&2; exit 2; }
    # Upstream --check validates script syntax/types without loading weights.
    # No rendering here: GPU work must be scheduled by MAG's thermal-aware worker.
    cd "$LAB"
    HIP_VISIBLE_DEVICES="" ROCR_VISIBLE_DEVICES="" LD_LIBRARY_PATH="$ROCM/lib" \
      taskset -c 28-55 "$BUILD/bin/sd-cli" -M dgl --script "$DGL" --check
    ;;
esac
